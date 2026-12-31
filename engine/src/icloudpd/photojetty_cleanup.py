"""Managed post-backup cleanup. Never grant destructive CLI flags to the download worker."""
import datetime
import json
import logging
import os
import stat
import uuid
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace

from icloudpd.photojetty_inventory import encode, file_proof, stamp
from icloudpd.prune import library_photo_ids, MEDIA_EXTENSIONS
from pyicloud_ipd.services.photos import missing_master_ids

logger = logging.getLogger(__name__)
LOCAL_DELETE = '同步删除本地文件'


def _log_path(path):
    return str(path).replace('\r', '\\r').replace('\n', '\\n')


class Cleanup:
    def __init__(self, inv, rules):
        self.inv, self.rules, self.db = inv, rules, inv.db
        self.held = self.done = self.quarantined = 0
        self.local_holds = set()
        self.notice: str | None = None
        self.db.execute("""CREATE TEMP TABLE cleanup_candidates(
            asset TEXT PRIMARY KEY, revision TEXT, master TEXT, name TEXT, required TEXT, outcome TEXT, age INTEGER)""")

    def remember(self, item, outcome):
        required = {}
        for size, version in item.versions.items():
            if size.value in ('original','alternative','adjusted'):
                required[type(size).__name__+':'+size.value] = [version.checksum,version.size]
        age = ((datetime.datetime.now(datetime.timezone.utc)-item.created).days
               if item.has_asset_date else None)
        self.db.execute("INSERT OR REPLACE INTO cleanup_candidates VALUES(?,?,?,?,?,?,?)",
            (item._asset_record.get('recordName'),item._asset_record.get('recordChangeTag'),
             item.id,item.filename,encode(required),outcome,age))

    def gate(self, rule, asset, rev, path, evidence=None):
        inv = self.inv
        return encode([rule,asset,rev,str(path),inv.zone,inv.volume,inv.settings,evidence])

    def ticket(self, rule, asset, rev, path, detail=None, *, require_choice=False, evidence=None):
        """A previously disputed operation never becomes automatic just because evidence improved."""
        inv=self.inv
        key=self.gate(rule,asset,rev,path,evidence)
        row=self.db.execute("""SELECT id,decision,excluded_run FROM backup_conflict
            WHERE (task,account,destination)=(?,?,?) AND json_extract(observation,'$.gate')=?""",(*inv.scope,key)).fetchone()
        if (row and row[1] in ('verified','running','interrupted')) or self.db.execute("""
            SELECT 1 FROM cleanup_completed_gate WHERE (task,account,destination,gate)=(?,?,?,?)
            """,(*inv.scope,key)).fetchone():
            return False
        if row and row[1]=='retry':
            if rule==LOCAL_DELETE:
                self.db.execute("""UPDATE backup_conflict SET decision='open',archived=0,keep=0,
                    approval_stamp=NULL,claim=NULL,excluded_run=NULL,retry_revoked=1
                    WHERE id=? AND decision='retry'""",(row[0],))
            elif row[2]!=inv.run and not detail:
                return row[0]
        previous = asset and self.db.execute("""SELECT 1 FROM backup_conflict WHERE
            (task,account,destination)=(?,?,?) AND json_extract(observation,'$.asset')=? AND
            json_extract(observation,'$.rule')=? AND decision!='verified' LIMIT 1""",(*inv.scope,asset,rule)).fetchone()
        if detail or require_choice or row or previous:
            if not row:
                obs=dict(gate=key,asset=asset,version=rev,path=str(path),reason="cleanup",
                         detail=detail or '请确认此项清理对象',rule=rule,can_retry=True,
                         cleanup_settings=inv.settings)
                self.db.execute("""INSERT INTO backup_conflict(task,account,destination,observation,last_run)
                    VALUES(?,?,?,?,?)""",(*inv.scope,encode(obs),inv.run))
            else:
                self.db.execute("""UPDATE backup_conflict SET last_run=?,decision=CASE
                    WHEN decision='retry' AND ? AND excluded_run IS NOT ? THEN 'open' ELSE decision END
                    ,observation=CASE WHEN ? IS NOT NULL
                    THEN json_set(observation,'$.detail',?) ELSE observation END
                    WHERE id=?""",(inv.run,bool(detail),inv.run,detail,detail,row[0]))
            if rule == LOCAL_DELETE:
                self.local_holds.add(str(path))
                logger.warning("Cleanup held: %s — %s",detail or '待确认本地清理',_log_path(path))
            self.held+=1
            return False
        return True

    def claim_ticket(self, permit, *, approval=None):
        if type(permit) is int:
            changed=self.db.execute("""UPDATE backup_conflict
                SET decision='running',claim=?,approval_stamp=NULL,
                    last_run=?
                WHERE id=? AND decision=? AND excluded_run IS NOT ?
                AND approval_stamp IS ? AND archived=0
                AND (? IS NOT NULL OR json_extract(observation,'$.rule') IS NOT ?)""",
                (self.inv.run,self.inv.run,permit,'allow_delete' if approval is not None else 'retry',
                 self.inv.run,approval,approval,LOCAL_DELETE))
            if changed.rowcount!=1:
                self.held+=1
                return False
        return True

    def move_group(self,permit,paths,*,remove,approval=None):
        if not self.claim_ticket(permit,approval=approval):
            if approval is not None:
                logger.warning("Cleanup held: 放行已变化，未删除 — %s",_log_path(paths[0][0]))
            return
        ticket_id = permit if type(permit) is int else None
        try:
            if approval is not None:
                self.move_batch(list(paths), remove=remove, approved=True, ticket_id=ticket_id)
            else:
                self.move_batch(list(paths), remove=remove, ticket_id=ticket_id)
        except Exception:
            if ticket_id is not None:
                self.db.execute(
                    "UPDATE backup_conflict SET decision='interrupted',claim=NULL,approval_stamp=NULL "
                    "WHERE id=? AND decision='running'",
                    (ticket_id,),
                )
            raise

    def finish_ticket(self, permit, outcome):
        if type(permit) is int:
            self.db.execute("""UPDATE backup_conflict SET decision='verified',claim=NULL,
                cleanup_outcome=? WHERE id=?""",(outcome,permit))

    def refs(self, asset, *, current=False):
        q="""SELECT resource,path,stamp,verified FROM inventory_reference
            WHERE (task,account,destination)=(?,?,?) AND json_extract(resource,'$.asset')=?"""
        args=(*self.inv.scope,asset)
        if current:
            q+=' AND last_run=?'
            args+= (self.inv.run,)
        return [(json.loads(r),Path(p),json.loads(s),v) for r,p,s,v in self.db.execute(q,args)
                if json.loads(r)['zone']==self.inv.zone and json.loads(r)['volume']==self.inv.volume]

    def matches(self, path, proof):
        return (proof and any(path.is_relative_to(root) for root in self.inv.roots)
                and path.parent.resolve()==path.parent and stamp(path)==proof)

    def cloud(self, library, candidate, rule, delete, *, list_proof=None):
        asset,rev,master,name,required,outcome,_=candidate
        refs=self.refs(asset,current=True)
        def ok():
            if list_proof and stamp(list_proof[0])!=list_proof[1]:
                return False
            versions=json.loads(required)
            components={r['component']:(r,p,s) for r,p,s,v in refs if v and r['version']==rev
                        and r['master']==master and self.matches(p,s)}
            if not rev or not master or outcome not in ('existing','downloaded') or 'AssetVersionSize:original' not in versions:
                return False
            for key,(checksum,size) in versions.items():
                if not checksum or not size or key not in components:
                    return False
                r,p,s=components[key]
                if r['resource']!=checksum or s[2]!=size:
                    return False
                if key.startswith('AssetVersionSize:'):
                    xmp=components.get('xmp:'+key.split(':')[1])
                    if not xmp or xmp[1]!=Path(str(p)+'.xmp') or xmp[0]['resource']!=checksum:
                        return False
            return True
        path=next((p for r,p,_,_ in refs if r['component']=='AssetVersionSize:original'),name)
        self.inv.guard()
        permit=self.ticket(rule,asset,rev,path,None if ok() else '原件、XMP、云端版本或实况组件未全部验证',
                           require_choice=bool(list_proof),evidence=list_proof)
        if not permit:
            return
        # Persist the exact request before sending. A lost response or crash never replays it.
        key=encode([self.inv.scope,self.inv.zone,asset,rev])
        self.inv.guard()
        if not ok():
            self.ticket(rule,asset,rev,path,'执行前本地文件已变化',evidence=list_proof)
            return
        auto = permit is True
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            sent=self.db.execute('SELECT state FROM cleanup_request WHERE identity=?',(key,)).fetchone()
            if sent and sent[0]=='done':
                # The request ledger records the outcome, not which run sent it.
                if not auto:
                    self.db.execute("""UPDATE backup_conflict SET decision='changed',excluded_run=NULL,
                        observation=json_set(observation,'$.detail','该云端版本已有成功删除记录，本轮未发送请求')
                        WHERE id=? AND decision='retry' AND archived=0""",(permit,))
                return
            if auto:
                obs=dict(gate=self.gate(rule,asset,rev,path,list_proof),asset=asset,version=rev,
                         path=str(path),reason='cleanup',rule=rule,cleanup_settings=self.inv.settings)
                permit=self.db.execute("""INSERT INTO backup_conflict
                    (task,account,destination,observation,last_run,decision,claim)
                    VALUES (?,?,?,?,?,'running',?)""",
                    (*self.inv.scope,encode(obs),self.inv.run,self.inv.run)).lastrowid
            elif not self.claim_ticket(permit):
                return
            if sent:
                # A pending request from an older build may not have a recovery row.
                self.interrupt_cloud(permit)
                return
            self.db.execute("INSERT INTO cleanup_request VALUES(?,'pending')",(key,))
        item=SimpleNamespace(_asset_record={'recordName':asset,'recordChangeTag':rev})
        try:
            done=delete(logging.getLogger(__name__),library,item,lambda _:name)
        except Exception:
            done=False
        if done:
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                self.db.execute("UPDATE cleanup_request SET state='done' WHERE identity=?",(key,))
                if auto:
                    self.db.execute('DELETE FROM backup_conflict WHERE id=?',(permit,))
                else:
                    self.finish_ticket(permit, 'cloud_deleted')
            self.done+=1
        else:
            self.interrupt_cloud(permit)

    def interrupt_cloud(self, permit):
        self.db.execute("""UPDATE backup_conflict SET decision='interrupted',claim=NULL,
            observation=json_set(observation,'$.interrupted_state','cloud_unknown') WHERE id=?""",(permit,))

    def cloud_list(self, library, delete):
        from icloudpd.base import read_delete_list, _asset_names, _entry_matches, _asset_size
        path=Path(self.inv.roots[0])/self.rules['delete_list']
        before=stamp(path)
        if not before:
            raise ValueError('清单不可读')
        entries=read_delete_list(str(path),bool(self.rules.get('delete_list_allow_undated')))
        if len(entries)>self.rules.get('delete_list_max',50):
            raise ValueError('清单超过上限')
        by_name={}
        for e in entries:
            by_name.setdefault(e.key,[]).append(e)
        found={e.line:set() for e in entries}
        def inspect(item):
            if _asset_size(item) is None:
                # A missing original could match a suffixed name; no destructive guess.
                raise ValueError('图库含缺失原件信息的记录，无法排除清单重名')
            for name in _asset_names(item):
                for e in by_name.get(name,()):
                    if _entry_matches(e,item):
                        found[e.line].add((item._asset_record['recordName'],item._asset_record.get('recordChangeTag')))
        library_photo_ids(library,inspect)
        if stamp(path)!=before:
            raise ValueError('清单已变化')
        # A failed read or incomplete enumeration never retires approvals.
        # Only supersede grants tied to a different, fully read version of this list.
        self.db.execute("""UPDATE backup_conflict SET decision='changed',keep=0,excluded_run=NULL,
            observation=json_set(observation,'$.detail','删除清单已换版，原授权已失效')
            WHERE (task,account,destination)=(?,?,?) AND decision='retry' AND archived=0
              AND json_extract(observation,'$.rule')='按清单删除'
              AND json_extract(observation,'$.cleanup_settings')=?
              AND json_extract(json_extract(observation,'$.gate'),'$[4]')=json(?)
              AND json_extract(json_extract(observation,'$.gate'),'$[5]')=json(?)
              AND json_extract(json_extract(observation,'$.gate'),'$[7][0]')=?
              AND json_extract(json_extract(observation,'$.gate'),'$[7][1]')<>json(?)""",
            (*self.inv.scope,self.inv.settings,encode(self.inv.zone),encode(self.inv.volume),str(path),encode(before)))
        for e in entries:
            if stamp(path)!=before:
                raise ValueError('清单已变化')
            if len(found[e.line])!=1:
                self.ticket('按清单删除',None,None,f'{path.name} · 第 {e.line} 行：{e.name}','清单项没有唯一匹配的云端资产')
                continue
            asset,rev=next(iter(found[e.line]))
            row=self.db.execute('SELECT * FROM cleanup_candidates WHERE asset=? AND revision=?',(asset,rev)).fetchone()
            if row:
                self.cloud(library,row,'按清单删除',delete,list_proof=[str(path),before,e.line])
            else:
                self.ticket('按清单删除',asset,rev,e.name,'不在本轮已备份范围')

    def referenced_elsewhere(self, asset, path, proof):
        rows = self.db.execute("""SELECT path, stamp FROM inventory_reference WHERE (path=? OR
            (json_extract(stamp,'$[0]')=? AND json_extract(stamp,'$[1]')=?))
            AND NOT ((task,account,destination)=(?,?,?) AND json_extract(resource,'$.asset')=?
            AND json_extract(resource,'$.zone')=json(?))""",
            (str(path),proof[0],proof[1],*self.inv.scope,asset,encode(self.inv.zone))).fetchall()
        target = str(path)
        for other_path, raw_stamp in rows:
            if other_path == target:
                try:
                    other_stamp = json.loads(raw_stamp) if raw_stamp else None
                except (TypeError, ValueError):
                    return True
                if other_stamp is None or other_stamp == proof:
                    return True
                continue
            try:
                st = os.stat(other_path, follow_symlinks=False)
            except FileNotFoundError:
                continue
            except OSError:
                return True
            if (st.st_dev, st.st_ino) == (proof[0], proof[1]):
                return True
        return False

    def local_blockers(self, asset, refs, media, require_xmp):
        if not media or not media[0]['version']:
            return '缺少已登记的原件或版本'
        revision = media[0]['version']
        issues = []
        if require_xmp and not any(p == Path(str(media[1])+'.xmp') for _,p,_,_ in refs):
            issues.append('缺少已登记的原件 XMP')
        for ref,path,proof,verified in refs:
            sidecar = ref['component'].startswith('xmp:')
            kind = 'XMP' if sidecar else '媒体'
            if not os.path.lexists(path):
                issues.append(f'已登记的 {kind} 缺失：{_log_path(path.name)}')
            elif not verified or not ref.get('resource') or not ref.get('master'):
                issues.append(f'{kind} 未通过归属核验：{_log_path(path.name)}')
            elif not self.matches(path,proof):
                issues.append(f'{kind} 文件状态变化：{_log_path(path.name)}')
            elif self.referenced_elsewhere(asset,path,proof):
                issues.append(f'其他资产仍引用此文件：{_log_path(path.name)}')
            if ref['version'] != revision:
                issues.append(f'{"XMP" if sidecar else "原件"}登记版本冲突：{_log_path(path.name)}')
        return '；'.join(dict.fromkeys(issues))

    def approved_local(self, asset, media, refs, deleted):
        ref,path = media
        inv = self.inv
        row = self.db.execute("""SELECT id,approval_stamp FROM backup_conflict
            WHERE (task,account,destination)=(?,?,?) AND decision='allow_delete' AND archived=0
            AND excluded_run IS NOT ? AND json_extract(observation,'$.gate')=?""",
            (*inv.scope,inv.run,self.gate(LOCAL_DELETE,asset,ref['version'],path))).fetchone()
        if not row:
            return False
        key, raw = row
        if not raw:
            return False
        proof = json.loads(raw)
        # A grant waives sidecar/history checks, never a change to the approved
        # file, an active reference, or an unproven cloud/local match.
        bound = any(p==path and s==proof and verified and r['component']=='AssetVersionSize:original'
                    and r['version']==ref['version'] and r.get('resource') and (asset,r.get('master')) in deleted
                    for r,p,s,verified in refs)
        if not bound or not self.matches(path,proof) or self.referenced_elsewhere(asset,path,proof):
            return False
        self.move_group(key,[(path,proof)],remove=True,approval=raw)
        return True

    def expire_local_approvals(self):
        # A valid scan that could not claim a queued grant revokes it, rather
        # than leaving it armed for an unrelated later scan.
        inv = self.inv
        revoked = self.db.execute("""UPDATE backup_conflict
            SET decision='open',approval_stamp=NULL,last_run=?
            WHERE (task,account,destination)=(?,?,?) AND decision='allow_delete'
            AND excluded_run IS NOT ? RETURNING json_extract(observation,'$.path')""",
            (inv.run,*inv.scope,inv.run)).fetchall()
        for path, in revoked:
            if path not in self.local_holds:
                self.held += 1
            logger.warning("Cleanup held: 单文件放行未通过复核，已撤销 — %s", _log_path(path))

    def local(self, library, full):
        inv=self.inv
        require_xmp=bool(self.rules.get('prune_orphans'))
        if require_xmp and self.rules.get('auto_delete'):
            self.notice = '同步删除和孤立文件隔离只能选择一种，请修改任务设置。'
            return
        rule='隔离孤立文件' if require_xmp else LOCAL_DELETE
        if not full or (rule=='隔离孤立文件' and library.library_type!='shared'):
            self.notice = '未取得所需图库的完整清单，未检查本地文件是否失去引用'
            return
        visible={a:m for a,m in self.db.execute('SELECT asset,master FROM inventory_asset WHERE run=?',(inv.run,))}
        active=library_photo_ids(library,expected_visible=visible)
        deleted=set()
        if self.rules.get('auto_delete'):
            album=library.recently_deleted
            n=len(album)
            deleted={(i._asset_record['recordName'],i.id) for i in album}
            if len(deleted)!=n or len(album)!=n or missing_master_ids(album):
                raise ValueError('最近删除清单不完整')
        rows=self.db.execute("""SELECT DISTINCT json_extract(resource,'$.asset') FROM inventory_reference
            WHERE (task,account,destination)=(?,?,?)""",inv.scope).fetchall()
        # Consume the previous complete pass. A gap, interruption or upgrade
        # cannot make an older per-asset observation count as the previous pass.
        previous = self.db.execute(
            "DELETE FROM cleanup_baseline WHERE task=? RETURNING run", (inv.task,)
        ).fetchone()
        for (asset,) in rows:
            key=encode([inv.scope,inv.zone,inv.volume,inv.settings,asset])
            refs=self.refs(asset)
            if asset in visible or any(r['master'] in active for r,*_ in refs):
                self.db.execute('DELETE FROM cleanup_absence WHERE identity=?',(key,))
                continue
            if not refs or not any(os.path.lexists(p) for _,p,_,_ in refs):
                continue
            if self.rules.get('auto_delete') and not any((asset,r['master']) in deleted for r,*_ in refs):
                continue
            prior=self.db.execute('SELECT run FROM cleanup_absence WHERE identity=?',(key,)).fetchone()
            self.db.execute('INSERT OR REPLACE INTO cleanup_absence VALUES(?,?)',(key,inv.run))
            if not prior or prior != previous or prior[0]==inv.run:
                continue
            media=next(((r,p) for r,p,_,_ in refs if r['component']=='AssetVersionSize:original'),None)
            rev=media[0]['version'] if media else None
            paths={p:s for _,p,s,_ in refs}
            inv.guard()
            if rule==LOCAL_DELETE and media and self.approved_local(asset,media,refs,deleted):
                continue
            detail=self.local_blockers(asset,refs,media,require_xmp)
            permit=self.ticket(rule,asset,rev,media[1] if media else refs[0][1],detail or None)
            if not permit:
                continue
            self.move_group(permit,paths.items(),remove=rule==LOCAL_DELETE)
        if rule==LOCAL_DELETE:
            self.expire_local_approvals()
        self.db.execute("INSERT INTO cleanup_baseline(task,run) VALUES(?,?)", (inv.task,inv.run))
        if self.rules.get('prune_orphans_adopt_existing'):
            # Adoption of an unindexed file is never automatic. Restrict to flat orphan
            # candidates and re-enumerate all visible and hidden expected names before moving.
            if self.rules.get('folder_structure')!='none':
                return
            from icloudpd.base import _asset_names
            names=set()
            def reserve(item):
                for name in _asset_names(item):
                    names.update((name.casefold(),(name+'.xmp').casefold()))
            library_photo_ids(library,reserve,expected_visible=visible)
            children=list(Path(inv.roots[0]).iterdir())
            from collections import Counter
            stems=Counter(p.stem.casefold() for p in children)
            filenames={p.name.casefold() for p in children}
            for p in children:
                if p.suffix.lower() not in MEDIA_EXTENSIONS or p.name.casefold() in names:
                    continue
                proof=stamp(p)
                if not proof or self.db.execute('SELECT 1 FROM inventory_reference WHERE path=?',(str(p),)).fetchone():
                    continue
                # Never move just one component of an unindexed Live Photo or sidecar pair.
                siblings=stems[p.stem.casefold()]>1 or (p.name+'.xmp').casefold() in filenames
                permit=self.ticket('隔离未认领文件',None,None,p,
                                   '有同名组件，需要先核对归属' if siblings else None,
                                   require_choice=True,evidence=proof)
                if permit:
                    self.move_group(permit,[(p,proof)],remove=False)

    def move_batch(self, paths, *, remove, approved=False, ticket_id=None):
        if not paths:
            return
        inv = self.inv
        moved = deleted = 0
        recovery_id = None
        manifests = []
        slots = []
        created_slots = []
        created_manifests = []
        created_batches = []
        try:
            inv.guard()
            if not all(self.matches(path, proof) for path, proof in paths):
                raise ValueError('本地文件发生变化')

            # Use one batch ID but stage on each source volume, with a recovery map
            # written before any rename. An interrupted batch is never replayed.
            batch = uuid.uuid4().hex
            quarantine = '.icloudpd-pruned'
            manifest = 'recovery.json'
            components = [
                (path, proof, next(Path(r) for r in inv.roots if path.is_relative_to(r)), str(i))
                for i, (path, proof) in enumerate(paths)
            ]
            recovery = [
                {'original': str(path), 'quarantined': str(root / quarantine / batch / slot / path.name)}
                for path, _, root, slot in components
            ]
            flags = os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW

            def proof_at(fd, name):
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    raise ValueError('本地文件发生变化')
                return file_proof(st)

            with ExitStack() as stack:
                def pin(name, parent=None):
                    fd = os.open(name, flags, dir_fd=parent)
                    stack.callback(os.close, fd)
                    return fd

                roots = {}
                for root in dict.fromkeys(c[2] for c in components):
                    inv.guard()
                    rootfd = pin(root)
                    try:
                        os.mkdir(quarantine, 0o700, dir_fd=rootfd)
                    except FileExistsError:
                        pass
                    qfd = pin(quarantine, rootfd)
                    os.mkdir(batch, 0o700, dir_fd=qfd)
                    created_batches.append(root / quarantine / batch)
                    bfd = pin(batch, qfd)
                    fd = os.open(manifest, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600, dir_fd=bfd)
                    created_manifests.append(root / quarantine / batch / manifest)
                    with os.fdopen(fd, 'w', encoding='utf-8') as stream:
                        json.dump(recovery, stream, ensure_ascii=True, indent=2)
                        stream.flush()
                        os.fsync(stream.fileno())
                    for parent in (bfd, qfd, rootfd):
                        os.fsync(parent)
                    roots[root] = rootfd, qfd, bfd

                manifests = [str(root / quarantine / batch / manifest) for root in roots]
                observation = encode(dict(reason='cleanup_recovery', path=str(components[0][0]),
                                          recovery_paths=manifests, ticket_id=ticket_id))
                # The worker connection is autocommit. This is visible to the server
                # before the first rename, even if the worker never emits a log.
                recovery_id = self.db.execute("""INSERT INTO backup_conflict
                    (task,account,destination,observation,last_run,decision,claim)
                    VALUES (?,?,?,?,?,'running',?)""", (*inv.scope, observation, inv.run, inv.run)).lastrowid

                staged = []
                for path, proof, root, slot in components:
                    rootfd, _, bfd = roots[root]
                    src = rootfd
                    for segment in path.relative_to(root).parts[:-1]:
                        src = pin(segment, src)
                    os.mkdir(slot, 0o700, dir_fd=bfd)
                    created_slots.append(root / quarantine / batch / slot)
                    dst = pin(slot, bfd)
                    slots.append((bfd, slot))
                    inv.guard()
                    if not self.matches(path, proof) or proof_at(src, path.name) != proof:
                        raise ValueError('本地文件发生变化')
                    os.rename(path.name, path.name, src_dir_fd=src, dst_dir_fd=dst)
                    moved += 1
                    moved_proof = proof_at(dst, path.name)
                    if moved_proof[:4] != proof[:4]:
                        raise ValueError('移动时文件发生变化，已保留隔离副本')
                    staged.append((dst, path.name, moved_proof))
                    for parent in (dst, bfd, src):
                        os.fsync(parent)

                # A failed pre-commit check must leave every staged component recoverable.
                inv.guard()
                for dst, name, proof in staged:
                    if proof_at(dst, name) != proof:
                        raise ValueError('隔离文件发生变化')
                if remove:
                    for (dst, name, proof), (original, *_) in zip(staged, components, strict=True):
                        inv.guard()
                        if proof_at(dst, name) != proof:
                            raise ValueError('隔离文件发生变化')
                        os.unlink(name, dir_fd=dst)
                        deleted += 1
                        self.done += 1
                        logger.info("Deleted %s (%s)", _log_path(original),
                                    '单文件放行' if approved else '本地同步清理')
                        os.fsync(dst)
                else:
                    self.quarantined += moved
                    for entry in recovery:
                        logger.info("Quarantined %s to %s", _log_path(entry['original']), _log_path(entry['quarantined']))

                with self.db:
                    self.db.execute('BEGIN IMMEDIATE')
                    for original, proof, *_ in components:
                        encoded_proof = encode(proof)
                        self.db.execute(
                            """DELETE FROM inventory_reference
                               WHERE (task,account,destination)=(?,?,?) AND path=? AND stamp=?""",
                            (*inv.scope, str(original), encoded_proof),
                        )
                        self.db.execute(
                            """DELETE FROM inventory_mov_equivalence
                               WHERE (task,account,destination)=(?,?,?) AND path=? AND stamp=?""",
                            (*inv.scope, str(original), encoded_proof),
                        )
                    self.finish_ticket(ticket_id, 'local_deleted' if remove else 'isolated')
                    self.db.execute("DELETE FROM backup_conflict WHERE id=?", (recovery_id,))
                recovery_id = None
                if remove:
                    # The media has already been deleted. A metadata cleanup failure
                    # must not misreport it as an interrupted media operation.
                    try:
                        for bfd, slot in slots:
                            os.rmdir(slot, dir_fd=bfd)
                        for _, qfd, bfd in roots.values():
                            os.unlink(manifest, dir_fd=bfd)
                            os.rmdir(batch, dir_fd=qfd)
                    except OSError as exc:
                        logger.warning("Could not remove empty cleanup batch %s: %s", batch, exc)
        except Exception:
            self.quarantined += moved - deleted
            if moved:
                if ticket_id is not None:
                    self.db.execute(
                        """UPDATE backup_conflict SET decision='interrupted',claim=NULL,approval_stamp=NULL,
                           observation=json_set(observation,'$.interrupted_state','partial','$.recovery_paths',json(?))
                           WHERE id=?""",
                        (json.dumps(manifests), ticket_id),
                    )
                    if recovery_id is not None:
                        self.db.execute("DELETE FROM backup_conflict WHERE id=?", (recovery_id,))
                elif recovery_id is not None:
                    self.db.execute("""UPDATE backup_conflict SET decision='interrupted',claim=NULL
                        WHERE id=?""", (recovery_id,))
                for path in manifests:
                    logger.warning("Cleanup batch interrupted: %d deleted, %d left in quarantine; recovery map: %s",
                                   deleted, moved - deleted, path)
            else:
                if recovery_id is not None:
                    self.db.execute("DELETE FROM backup_conflict WHERE id=?", (recovery_id,))
                if ticket_id is not None:
                    self.db.execute(
                        "UPDATE backup_conflict SET decision='open',claim=NULL,approval_stamp=NULL WHERE id=?",
                        (ticket_id,),
                    )
                for p in created_slots:
                    try:
                        os.rmdir(p)
                    except OSError:
                        pass
                for p in created_manifests:
                    try:
                        os.unlink(p)
                    except OSError:
                        pass
                for p in created_batches:
                    try:
                        os.rmdir(p)
                    except OSError:
                        pass
            raise

    def finish(self, library, full, delete):
        if self.rules.get('auto_delete') or self.rules.get('prune_orphans'):
            self.local(library,full)
        elif self.rules.get('delete_list'):
            self.cloud_list(library,delete)
        else:
            days=self.rules.get('keep_icloud_recent_days')
            for row in self.db.execute('SELECT * FROM cleanup_candidates'):
                if self.rules.get('delete_after_download') and row[5]=='downloaded':
                    self.cloud(library,row,'下载后删除云端原件',delete)
                elif self.rules.get('delete_after_download') and row[5]=='existing':
                    # A held download may now be verified. Only revisit an existing ticket.
                    if self.db.execute("""SELECT 1 FROM backup_conflict WHERE (task,account,destination)=(?,?,?)
                        AND json_extract(observation,'$.asset')=? AND json_extract(observation,'$.rule')=?""",
                        (*self.inv.scope,row[0],'下载后删除云端原件')).fetchone():
                        self.cloud(library,row,'下载后删除云端原件',delete)
                elif days is not None and row[6] is not None and row[6]>=days:
                    self.cloud(library,row,'按天数清理云端',delete)
                elif self.rules.get('delete_after_download') and row[5]=='failed':
                    self.cloud(library,row,'下载后删除云端原件',delete)

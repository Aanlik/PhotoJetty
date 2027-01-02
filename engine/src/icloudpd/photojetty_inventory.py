"""Component-level observations for the PhotoJetty host. No removal operations."""
from contextvars import ContextVar
import json
import os
from pathlib import Path
import socket
import logging
import sqlite3
import stat

from icloudpd.photojetty_mov import timestamp_fields
from icloudpd.photojetty_stage import check_storage

active = ContextVar("photojetty_inventory", default=None)
published = ContextVar("photojetty_published", default=None)


_CONTENT_FIELDS = ('zone', 'volume', 'asset', 'master', 'component', 'resource', 'media_type', 'expected')


def _same_content(a, b):
    return all(a.get(k) and a.get(k) == b.get(k) for k in _CONTENT_FIELDS)


def stamp(path):
    try:
        info = os.stat(path, follow_symlinks=False)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        return None
    return file_proof(info)


def file_proof(info):
    return [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]


def encode(value):
    return json.dumps(value, sort_keys=True)


def authorize_publication():
    owner = active.get()
    if owner is not None:
        owner.guard()
    elif fd := os.environ.get('PHOTOJETTY_GUARD_FD'):
        check_host(int(fd))


def check_host(fd):
    with socket.socket(fileno=os.dup(fd)) as sock:
        sock.sendall(b'?')
        if sock.recv(1) != b'!':
            raise OSError("Archive authorization expired")


class Inventory:
    def __init__(self, spec, zone):
        self.db = sqlite3.connect(spec["db"], isolation_level=None)
        self.run = spec["run"]
        self.zone = dict(zone)
        self.volume = spec["volume"]
        self.guard_fd = spec["guard_fd"]
        self.cleanup_enabled = bool(spec.get("cleanup"))
        self.prepare = None
        self.roots = spec['roots']
        self.metadata_only = spec.get('metadata_scope') is not None
        if self.metadata_only:
            self.db.execute('PRAGMA query_only=ON')
            self.task,self.account,self.destination = spec['metadata_scope']
            return
        row = self.db.execute("SELECT task,account,destination,settings FROM inventory_scan WHERE run=?",
                              (self.run,)).fetchone()
        self.task, self.account, self.destination, self.settings = row
        rules = spec.get("cleanup") or {}
        self.local_cleanup = bool(rules.get("auto_delete")) != bool(rules.get("prune_orphans"))
        if not self.local_cleanup or spec.get("scratch_pending"):
            self.invalidate_baseline()
        self.db.execute("UPDATE inventory_scan SET zone=? WHERE run=?",(encode(self.zone),self.run))
        self.db.execute("""UPDATE backup_conflict SET decision='changed',keep=0
                WHERE task=? AND account=? AND decision IN ('open','keep','save','verify','mismatch')
                AND json_extract(observation,'$.settings') IS NOT NULL
                AND (destination!=? OR json_extract(observation,'$.settings')!=?
                     OR json_extract(observation,'$.zone')!=json(?))""",
                (*self.scope,self.settings,encode(zone)))

    def close(self):
        self.db.close()

    def guard(self):
        check_host(self.guard_fd)

    def observe(self, observation):
        if self.metadata_only:
            return
        if 'settings' in observation:
            return  # candidate() already persisted this observation before any decision
        self.db.execute("""INSERT INTO backup_conflict(task,account,destination,observation,last_run)
                       VALUES(?,?,?,?,?) ON CONFLICT(task,account,destination,observation)
                       DO UPDATE SET last_run=excluded.last_run,decision=CASE WHEN (backup_conflict.decision='verified' OR (backup_conflict.decision='changed'
                            AND json_extract(excluded.observation,'$.reason')='transfer'))
                       THEN 'open' ELSE backup_conflict.decision END,
                       archived=CASE WHEN (backup_conflict.decision='verified' OR (backup_conflict.decision='changed'
                            AND json_extract(excluded.observation,'$.reason')='transfer')) THEN 0 ELSE backup_conflict.archived END""",
                       (*self.scope,encode(observation),self.run))

    def invalidate_baseline(self):
        if not self.metadata_only:
            self.db.execute("DELETE FROM cleanup_baseline WHERE task=?", (self.task,))

    def absence_key(self, asset):
        return encode([self.scope, self.zone, self.volume, self.settings, asset])

    def asset(self, photo):
        if self.metadata_only:
            return
        # Positive sightings refute absence even if this pass never reaches cleanup.
        if self.local_cleanup:
            self.db.execute("DELETE FROM cleanup_absence WHERE identity=?",
                            (self.absence_key(photo._asset_record.get("recordName")),))
        self.db.execute("INSERT OR REPLACE INTO inventory_asset VALUES(?,?,?,?,?)",
                        (self.run,encode(self.zone),photo._asset_record.get('recordName'),photo.id,
                         photo._asset_record.get('recordChangeTag')))

    def resource(self, photo, size, version):
        return dict(zone=self.zone,volume=self.volume,asset=photo._asset_record.get('recordName'),master=photo.id,
                    version=photo._asset_record.get('recordChangeTag'), component=type(size).__name__+':'+size.value,
                    resource=version.checksum, media_type=version.type, expected=version.size)

    @property
    def scope(self):
        return self.task,self.account,self.destination

    def record(self, resource, path, sig, verified, *, created=None):
        if self.metadata_only:
            return
        encoded_resource = encode(resource)
        self.db.execute("""INSERT INTO inventory_local VALUES(?,?,?)
                         ON CONFLICT(path,stamp) DO UPDATE SET source='created' WHERE excluded.source='created'""",
                        (path,encode(sig),'created' if (verified if created is None else created) else 'unknown'))
        self.db.execute("""INSERT OR REPLACE INTO inventory_reference VALUES(?,?,?,?,?,?,?,?)""",
                        (*self.scope, encoded_resource, path,encode(sig), verified,self.run))

        if verified:
            for (old_raw,) in self.db.execute(
                """SELECT resource FROM inventory_reference
                   WHERE (task,account,destination)=(?,?,?) AND path=? AND resource!=?""",
                (*self.scope, path, encoded_resource),
            ).fetchall():
                try:
                    old_ref = json.loads(old_raw)
                except (TypeError, ValueError):
                    continue
                if isinstance(old_ref, dict) and _same_content(old_ref, resource):
                    self.db.execute(
                        """DELETE FROM inventory_reference
                           WHERE (task,account,destination)=(?,?,?) AND path=? AND resource=?""",
                        (*self.scope, path, old_raw),
                    )
            # Successful exact transfers are verified. Older revisions of the same
            # asset/component are superseded, not evidence of their successful download.
            if all(resource.get(key) for key in ('asset','component','version','zone')):
                self.db.execute("""UPDATE backup_conflict
                    SET decision=CASE WHEN json_extract(observation,'$.version')=? THEN 'verified' ELSE 'changed' END,
                        keep=0,last_run=CASE WHEN json_extract(observation,'$.version')=? THEN ? ELSE last_run END
                    WHERE (task,account,destination)=(?,?,?) AND decision='open'
                    AND json_extract(observation,'$.asset')=?
                    AND json_extract(observation,'$.component')=? AND json_extract(observation,'$.reason')='transfer'
                    AND json_extract(observation,'$.zone')=json(?)
                    AND json_extract(observation,'$.volume')=json(?)
                    AND ((json_extract(observation,'$.version')=? AND json_extract(observation,'$.path')=?
                          AND json_extract(observation,'$.resource') IS ?)
                         OR json_extract(observation,'$.version')<>?)""",
                    (resource['version'],resource['version'],self.run,*self.scope,resource['asset'],
                     resource['component'],encode(resource['zone']),encode(resource['volume']),
                     resource['version'],path,resource['resource'],resource['version']))

    def trusted(self, resource, path):
        if not all(resource[k] for k in ('zone','asset','master','resource','expected')):
            return None
        def valid_match(p, s):
            absolute = Path(p)
            if (not any(absolute.is_relative_to(root) for root in self.roots)
                    or absolute.parent.resolve() != absolute.parent
                    or absolute.parent != Path(path).parent):
                return None
            sig = stamp(p)
            return sig if sig and encode(sig) == s else None
        lookup = """SELECT path,stamp,1 AS exact FROM inventory_reference WHERE
            (task,account,destination,resource)=(?,?,?,?) AND verified=1"""
        args = (*self.scope,encode(resource))
        if not self.metadata_only:
            lookup += """ UNION ALL SELECT path,stamp,0 FROM inventory_mov_equivalence
                WHERE (task,account,destination,resource)=(?,?,?,?)"""
            args += args
        for p,s,exact in self.db.execute("SELECT * FROM ("+lookup+") ORDER BY exact DESC,path=? DESC", (*args,path)):
            sig = valid_match(p, s)
            if sig:
                return p,sig,bool(exact)
        if self.metadata_only or not all(resource.get(k) for k in _CONTENT_FIELDS):
            return None
        fb_lookup = """SELECT resource,path,stamp,1 AS exact FROM inventory_reference WHERE
            (task,account,destination)=(?,?,?) AND json_extract(resource,'$.asset')=? AND verified=1
            UNION ALL SELECT resource,path,stamp,0 FROM inventory_mov_equivalence
            WHERE (task,account,destination)=(?,?,?) AND json_extract(resource,'$.asset')=?"""
        fb_args = (*self.scope, resource['asset'], *self.scope, resource['asset'])
        for raw_res,p,s,exact in self.db.execute(
                "SELECT * FROM ("+fb_lookup+") ORDER BY exact DESC,path=? DESC", (*fb_args,path)):
            try:
                ref = json.loads(raw_res)
            except (TypeError, ValueError):
                continue
            if not isinstance(ref, dict) or not _same_content(ref, resource):
                continue
            sig = valid_match(p, s)
            if sig:
                return p,sig,bool(exact)
        return None

    def compare_existing(self, parent_fd, name, proof, download_into, *, live_mov=False):
        """Compare the exact enumerated cloud component without writing a local copy."""
        different = timestamp_only = False
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=parent_fd)
        with os.fdopen(fd, 'rb') as source:
            if file_proof(os.fstat(source.fileno())) != proof:
                return 'changed'

            fields = iter(timestamp_fields(source, proof[2]) if live_mov else ())
            field = next(fields, None)

            def sink(size, request):
                nonlocal different, timestamp_only, field
                if size != proof[2]:
                    return 0
                with request(0) as response:
                    content_range = response.headers.get('Content-Range')
                    if response.status_code not in (200, 206) or (
                        (content_range or response.status_code == 206)
                        and content_range != f'bytes 0-{size-1}/{size}'
                    ):
                        return 0
                    count = 0
                    for chunk in response.iter_content(65536):
                        start = count
                        count += len(chunk)
                        if count > size:
                            return 0
                        local = source.read(len(chunk))
                        if local != chunk and not different:
                            segment = 0
                            while field and field[0] < count:
                                left, right = field
                                if right > start:
                                    boundary = max(0, left-start)
                                    if local[segment:boundary] != chunk[segment:boundary]:
                                        different = True
                                    segment = min(count, right)-start
                                if right > count:
                                    break
                                field = next(fields, None)
                            if local[segment:] != chunk[segment:]:
                                different = True
                            timestamp_only = True
                    return count

            if not download_into(sink):
                return 'open'
            if file_proof(os.fstat(source.fileno())) != proof:
                return 'changed'
            return 'mismatch' if different else 'equivalent' if timestamp_only else 'verified'

    def candidate(self, resource, path, eligible, download_into, *, xmp_requested=False):
        """Return actual destination, whether already verified, and any outstanding conflict."""
        path=os.path.abspath(path)
        sig=stamp(path)
        expected=resource['expected']
        root=next((r for r in self.roots if Path(path).is_relative_to(r)),None)
        parent=Path(path).parent
        # Reject links in ancestry; the host authorizes the configured target roots separately.
        valid_candidate=bool(root and parent.resolve()==parent and sig and expected and
                             all(resource[k] for k in ('zone','asset','master','version','resource')))
        eligible=bool(eligible and valid_candidate)
        obs=dict(**resource,path=path,actual=sig[2] if sig else None,stamp=sig,
                 reason='size' if sig and sig[2]!=expected else 'unverified',
                 can_save=eligible, xmp='unverified' if xmp_requested else 'not_requested',
                 settings=self.settings)
        encoded=encode(obs)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            # A changed version, path or inode invalidates that decision; never redirect it.
            self.db.execute("""UPDATE backup_conflict SET decision='changed',keep=0
                    WHERE task=? AND account=? AND destination=? AND decision IN ('open','keep','save','verify','mismatch')
                    AND json_extract(observation,'$.asset')=? AND json_extract(observation,'$.component')=?
                    AND json_extract(observation,'$.zone')=json_extract(?,'$.zone') AND observation!=?
                    AND json_extract(observation,'$.reason') IN ('size','unverified')""",
                    (*self.scope,resource['asset'],resource['component'],encoded,encoded))
            known=self.trusted(resource,path)
            if known:
                selected, proof, exact = known
                self.record(resource,selected,proof,exact,created=False)
                if not exact:
                    encoded_resource = encode(resource)
                    self.db.execute(
                        "INSERT OR REPLACE INTO inventory_mov_equivalence VALUES(?,?,?,?,?,?)",
                        (*self.scope, encoded_resource, selected, encode(proof)),
                    )
                    for (old_raw,) in self.db.execute(
                        """SELECT resource FROM inventory_mov_equivalence
                           WHERE (task,account,destination)=(?,?,?) AND path=? AND resource!=?""",
                        (*self.scope, selected, encoded_resource),
                    ).fetchall():
                        try:
                            old_ref = json.loads(old_raw)
                        except (TypeError, ValueError):
                            continue
                        if isinstance(old_ref, dict) and _same_content(old_ref, resource):
                            self.db.execute(
                                """DELETE FROM inventory_mov_equivalence
                                   WHERE (task,account,destination)=(?,?,?) AND path=? AND resource=?""",
                                (*self.scope, selected, old_raw),
                            )
                self.db.execute(
                    """UPDATE backup_conflict SET decision='verified',keep=0,claim=NULL,last_run=?,archived=0
                       WHERE task=? AND account=? AND destination=? AND observation=?
                       AND decision IN ('open','keep','verify','mismatch')""",
                    (self.run, *self.scope, encoded),
                )
                return selected,True,None
            if sig is None and not os.path.lexists(path):
                self.record(resource,path,None,False)
                return path,False,None
            # An unchanged, ordinary pre-existing file is not evidence of ownership.
            # Preserve a previous decision and surface any changed binding or shared path.
            clean_candidate = (sig and expected and sig[2]==expected and root and parent.resolve()==parent
                               and all(resource[k] for k in ('asset','master','resource','version','zone')))
            disputed = self.db.execute("""SELECT 1 FROM inventory_reference WHERE path=? AND
                (verified=1 OR stamp!=? OR resource!=? OR (task,account,destination)!=(?,?,?)) LIMIT 1""",
                (path,encode(sig),encode(resource),*self.scope)).fetchone()
            if disputed:
                self.db.execute("""UPDATE backup_conflict SET grouped=-1,archived=0 WHERE grouped=1 AND decision='open'
                    AND json_extract(observation,'$.path')=?""",(path,))
                self.db.execute("""UPDATE backup_conflict SET grouped=-1,archived=0
                    WHERE grouped=0 AND decision='keep' AND archived=1
                    AND json_extract(observation,'$.path')=?""",(path,))
            self.record(resource,path,sig,False)
            self.db.execute("""INSERT INTO backup_conflict(task,account,destination,observation,last_run)
                     VALUES(?,?,?,?,?) ON CONFLICT(task,account,destination,observation) DO UPDATE
                     SET last_run=excluded.last_run""",(*self.scope,encoded,self.run))
            key,decision,excluded_run,grouped=self.db.execute("""SELECT id,decision,excluded_run,grouped FROM backup_conflict WHERE task=?
                      AND account=? AND destination=? AND observation=?""",(*self.scope,encoded)).fetchone()
            if decision == 'changed':
                # Evidence may recur after a settings change. Reopen it without restoring any grant.
                self.db.execute("""UPDATE backup_conflict SET decision='open',archived=0,grouped=0,
                    excluded_run=NULL WHERE id=?""", (key,))
                decision, excluded_run, grouped = 'open', None, 0
            group=bool(clean_candidate and not disputed and grouped!=-1 and decision=='open')
            self.db.execute("UPDATE backup_conflict SET grouped=?,archived=CASE WHEN grouped=1 AND NOT ? THEN 0 ELSE archived END WHERE id=?",(-1 if disputed or grouped==-1 else group,group,key))
            if group or (decision=='verify' and excluded_run==self.run and valid_candidate and sig[2]==expected):
                return path,False,dict(obs,reason='pending_import')
            dest=parent/('PJ-copy-'+str(key)+Path(path).suffix)
            if decision in ('interrupted','saved'):
                # Never replay an interrupted repair. If the planned name is absent,
                # fresh evidence permits a new, explicit choice on a later run.
                state='interrupted' if os.path.lexists(dest) else 'open'
                self.db.execute("""UPDATE backup_conflict SET decision=?,archived=0,blocked_copy=?
                    WHERE id=?""", (state,str(dest) if state=='interrupted' else None,key))
                return path,False,obs
            if (excluded_run==self.run or not (
                (decision=='save' and eligible)
                or (decision=='verify' and valid_candidate and sig[2]==expected)
            )):
                return path,False,obs
            self.db.execute("UPDATE backup_conflict SET decision='running',claim=? WHERE id=?", (self.run,key))
        # The private staging file is downloaded using this enumerated photo and version.
        # A pinned parent plus an exclusive link keeps a racing external file untouched.
        state='interrupted'
        try:
            fd=os.open(parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
            try:
                def unchanged():
                    return stamp(path)==sig and os.path.samestat(os.fstat(fd),parent.stat())

                self.guard()
                if not unchanged():
                    state='interrupted'
                    return path,False,obs
                if decision=='verify':
                    result=self.compare_existing(fd,Path(path).name,sig,download_into,
                        live_mov=resource['component'].startswith('LivePhotoVersionSize:') and Path(path).suffix.lower()=='.mov')
                    self.guard()
                    if not unchanged():
                        state='interrupted'
                        return path,False,obs
                    if result not in ('verified','equivalent'):
                        state="interrupted" if result=="changed" else result
                        return path,False,obs
                    with self.db:
                        self.db.execute('BEGIN IMMEDIATE')
                        self.record(resource,path,sig,result=='verified',created=False)
                        if result == 'equivalent':
                            # Persist backup equivalence separately: cleanup reads only exact proofs.
                            self.db.execute("INSERT OR REPLACE INTO inventory_mov_equivalence VALUES(?,?,?,?,?,?)",
                                            (*self.scope,encode(resource),path,encode(sig)))
                        self.db.execute("UPDATE backup_conflict SET decision='verified',claim=NULL WHERE id=? AND claim=?",
                                        (key,self.run))
                    state='verified'
                    return path,True,None
                from icloudpd.photojetty_stage import staging
                from icloudpd.download import _publish_no_overwrite
                with staging(parent,'.pj-save-','media.partial') as scratch:
                    temp=Path(scratch)/'media.partial'
                    with os.fdopen(os.open(temp,os.O_WRONLY|os.O_NOFOLLOW),'wb') as stage:
                        def sink(size, request):
                            with request(0) as response:
                                if response.status_code not in (200,206):
                                    return 0
                                content_range=response.headers.get('Content-Range')
                                if (content_range or response.status_code==206) and content_range!=f'bytes 0-{size-1}/{size}':
                                    return 0
                                for chunk in response.iter_content(65536):
                                    if stage.tell()+len(chunk)>size:
                                        return 0
                                    stage.write(chunk)
                                stage.flush()
                                os.fsync(stage.fileno())
                                return stage.tell()
                        if not download_into(sink):
                            return path,False,obs
                        self.guard()
                        if not unchanged():
                            state='interrupted'
                            return path,False,obs
                        info=os.fstat(stage.fileno())
                        if info.st_size!=expected or not os.path.samestat(info,os.stat(temp,follow_symlinks=False)):
                            return path,False,obs
                        if not _publish_no_overwrite(logging.getLogger(__name__), str(temp),dest.name,
                                                     destination_fd=fd):
                            if os.path.lexists(dest):
                                state='interrupted'
                                self.db.execute('UPDATE backup_conflict SET blocked_copy=? WHERE id=? AND claim=?',
                                                (str(dest),key,self.run))
                            return path,False,obs
                    proof=stamp(dest)
                    if not proof or proof[:4]!=[info.st_dev,info.st_ino,expected,info.st_mtime_ns]:
                        return path,False,obs
                    with self.db:
                        self.db.execute('BEGIN IMMEDIATE')
                        self.record(resource,str(dest),proof,True)
                        self.db.execute("UPDATE backup_conflict SET decision='saved',claim=NULL WHERE id=? AND claim=?",
                                        (key,self.run))
                    state='saved'
                    return str(dest),False,None
            finally:
                os.close(fd)
        except OSError as error:
            check_storage(error)
            return path,False,obs
        finally:
            if state not in ('saved','verified'):
                self.db.execute("UPDATE backup_conflict SET decision=?,claim=NULL WHERE id=? AND claim=?",
                                (state,key,self.run))


def write_sidecar(logger, path, record, size, *, media_proof=None):
    """Publish only to an empty name; verify existing sidecars without adopting them."""
    from icloudpd.photojetty_stage import staging
    from icloudpd.download import _publish_no_overwrite
    from icloudpd.xmp_sidecar import render_xmp
    try:
        content = render_xmp(record,size)
    except Exception:
        return 'xmp',None
    try:
        if not os.path.lexists(path):
            with staging(os.path.dirname(path) or '.', '.pj-xmp-', 'sidecar') as tmp:
                stage=Path(tmp)/'sidecar'
                stage.write_bytes(content)
                before=stamp(stage)
                authorize_publication()
                if media_proof is not None and stamp(path[:-4]) != media_proof:
                    return 'unverified',None
                if _publish_no_overwrite(logger,str(stage),path):
                    after=stamp(path)
                    if before and after and before[:4]==after[:4]:
                        return 'created',after
                    return 'xmp',None
        if media_proof is not None and stamp(path[:-4]) != media_proof:
            return 'unverified',None
        before=stamp(path)
        if not before or before[2]!=len(content):
            return 'xmp_preserved',before
        with os.fdopen(os.open(path,os.O_NOFOLLOW|os.O_RDONLY|os.O_NONBLOCK),'rb') as f:
            if f.read(len(content)+1)!=content or stamp(path)!=before:
                return 'xmp_preserved',before
        return 'existing',before
    except OSError as error:
        check_storage(error)
        return 'xmp',None
    except ValueError:
        return 'xmp',None

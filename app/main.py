import asyncio
import fcntl
import hmac
import json
import logging
import secrets
import shutil
import sqlite3
import tempfile
import re
import os
import stat
import time
from contextlib import asynccontextmanager
from pathlib import Path

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from .destinations import Destinations
from . import backup_conflicts, conflict_workspace
from .gateway import Gateway, listener
from . import deployment
from . import config as task_config
from .config import Conflict
from .engine import execute, preview_options
from .events import EventLog, TERMINAL
from .retention import load_retention, save_retention
from .run_logs import CATEGORIES as LOG_CATEGORIES
from .discovery import DiscoveryCache, discover_account
from .trial_cleanup import TRIAL_DIR, cleanup_trials, preview_trials
from .authorized_mounts import AuthorizedVolume, NoDefaultVolume, migrate_legacy_bindings, ROOT_ID, _read_regular_marker, _write_marker_nofollow, list_roots, resolve_volume
from .update_check import check_latest_release
from .proxy import Ingress
from .runner import LaunchFailed, Runner
from .task_catalog import Catalog, task_alias
from .schedule_admin import ScheduleSyncFailed
from .notices import Notices
from .runtime_notices import RuntimeNotices
from .smtp_settings import SMTPSettings
from .notice_api import notice_response
from .volume import Volume, matches_mount, mount_id, storage_paths


HISTORY_MAINTENANCE_SECONDS = 1800


def _migrate_owner_marker(old_task, new_task, default_volume, state) -> bool:
    """Upgrade .owner HMAC when the same account switches archive_root/folder onto the same directory."""
    if old_task is None or new_task is None:
        return False
    if old_task.identity != new_task.identity:
        return False
    old_root = getattr(old_task, 'archive_root', None) or 'default'
    new_root = getattr(new_task, 'archive_root', None) or 'default'
    if (old_root, old_task.folder) == (new_root, new_task.folder):
        return False
    try:
        new_vol = resolve_volume(getattr(new_task, 'archive_root', None), default_volume, state)
        old_vol = resolve_volume(getattr(old_task, 'archive_root', None), default_volume, state)
        old_bound, new_bound = old_vol.check(), new_vol.check()
        old_path = old_vol.root / old_task.folder
        target_path = new_vol.root if new_task.folder == '.' else new_vol.root / new_task.folder
        dir_fd = os.open(target_path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return False
    try:
        existing = _read_regular_marker(dir_fd, '.owner')
        if existing is None:
            return False
        token = default_volume.token
        account = old_task.identity
        candidates = [hmac.digest(token, (f'{account}:{old_task.folder}').encode(), 'sha256')]
        if old_root != 'default':
            candidates.append(hmac.digest(token, (f'{old_root}:{account}:{old_task.folder}').encode(), 'sha256'))
        if not any(hmac.compare_digest(existing, cand) for cand in candidates):
            return False
        new_digest = (
            hmac.digest(token, (f'{new_root}:{account}:{new_task.folder}').encode(), 'sha256')
            if new_root != 'default'
            else hmac.digest(token, (f'{account}:{new_task.folder}').encode(), 'sha256')
        )
        if (old_vol.check() != old_bound or new_vol.check() != new_bound or
                not all(os.path.samestat(os.fstat(dir_fd), p.lstat()) for p in (old_path,target_path))):
            return False
        _write_marker_nofollow(dir_fd, '.owner', new_digest)
        return True
    except OSError:
        return False
    finally:
        os.close(dir_fd)


class UTCClock:
    @property
    def now(self):
        return int(time.time())


def event_response(runner, data, export):
    allowed = {'account_id','run_id','after','limit','latest','before'}
    if export:
        allowed = {'account_id','run_id','through'}
    allowed.update({'task_id','since','until','result'})
    if not isinstance(data,dict) or data.keys() - allowed:
        raise ValueError
    for key, size in [('account_id',32),('run_id',24)]:
        if key in data and (not isinstance(data[key],str) or len(data[key]) != size
                            or not re.fullmatch('[a-f0-9]+',data[key])):
            raise ValueError
    if 'task_id' in data and (not isinstance(data['task_id'],str)
            or not re.fullmatch('primary|[a-f0-9]{32}',data['task_id'])):
        raise ValueError
    if 'result' in data and (not isinstance(data['result'],str) or data['result'] not in TERMINAL):
        raise ValueError
    for key in ('since','until'):
        if key in data and (type(data[key]) is not int or not 0 <= data[key] < 2**53):
            raise ValueError
    if data.get('since',0)>=data.get('until',2**53):
        raise ValueError
    cursor = data.get('through') if export else data.get('after',0)
    if type(cursor) is not int or not 0 <= cursor < 2**53:
        raise ValueError
    if not export:
        if 'latest' in data and (data['latest'] is not True or cursor):
            raise ValueError
        if 'before' in data and (not data.get('latest') or type(data['before']) is not int
                                 or not 0 < data['before'] < 2**53):
            raise ValueError
        rows = runner.events(**data)
        limit=data.get('limit',100)
        older=len(rows)>limit
        rows=rows[-limit:]
        return dict(rows=rows, older=older, cursor=rows[-1]['seq'] if rows else cursor,
                    catalog=runner.event_catalog() if not cursor or rows else None)

    def pages():
        after = 0
        while True:
            page = runner.events(**data, after=after, limit=200)
            if not page:
                return
            yield EventLog.encode(page)
            after = page[-1]['seq']

    return StreamingResponse(pages(),media_type='application/x-ndjson',
                             headers={'Content-Disposition':'attachment; filename="photojetty.jsonl"'})


# Bound gateway identity lifetime; a normal end requests fresh authorization.
STREAM_TICKS = 40


async def event_stream(runner, data, authorized):
    if not isinstance(data, dict) or {'latest','before','limit'} & data.keys():
        raise ValueError
    query = dict(data)
    # Validate and fetch before committing the HTTP status.
    first = await asyncio.to_thread(event_response, runner, query, False)

    async def frames():
        for tick in range(STREAM_TICKS):
            if not authorized():
                return
            page = first if not tick else await asyncio.to_thread(event_response, runner, query, False)
            if not authorized():
                return
            if page['rows']:
                query['after'] = page['cursor']
                yield f"id: {page['cursor']}\ndata: {json.dumps(page,ensure_ascii=False)}\n\n"
            elif tick % 8 == 0:
                yield ': heartbeat\n\n'
            if len(page['rows']) < 100:
                await asyncio.sleep(0.5)
        yield 'event: end\ndata: null\n\n'

    return StreamingResponse(frames(),media_type='text/event-stream',
                             headers={'X-Accel-Buffering':'no'})


def create(root, volume, engine=execute, public=None, *, manual=False, notice_factory=None,
           smtp_key=None, smtp_prepare=None, schedule_clock=None,
           trusted_proxy=None, external_origin=None, gateway_origin=None,
           enable_scheduler=False, allow_http=False):
    ingress = Ingress.runtime(trusted_proxy, external_origin)
    if gateway_origin is not None:
        if ingress is not None:
            raise ValueError('网关不能与 TCP 反代共用')
        admin = ingress = Gateway(gateway_origin)
    else:
        from .admin import Admin
        admin = Admin(root)

    def identity(req):
        return admin.actor.get() if gateway_origin is not None else req.cookies.get('pj')

    from .upgrade import snapshot_before_upgrade
    snapshot_before_upgrade(root)
    runner = Runner(root, volume, engine, schedule_clock=schedule_clock)
    conflict_workspace.init(runner.db)
    discovery_cache = DiscoveryCache(runner.db)
    clock=schedule_clock or UTCClock()
    if getattr(deployment, 'SHARED_ARCHIVE', False):
        archive_label = 'PhotoJetty-V1（共享目录）'
    else:
        archive_label = '独立归档卷（/archive）'
    catalog = Catalog(root,runner,clock)
    migrate_legacy_bindings(root, catalog, runner.db)

    scan_lock = asyncio.Lock()

    def scan_trials():
        with runner.lock:
            known = {r[0] for r in runner.db.execute('SELECT id FROM sessions')}
            tasks = list(catalog.tasks())
            known.update(t.identity for t in tasks)
        destinations = Destinations(runner.state, volume)
        merged, issues, scanned = [], [], []
        for r in list_roots(volume, runner.state, archive_label):
            label = r['label']
            if not r['permission']['ok']:
                issues.append(f'{label}：存储不可用，请检查挂载和权限。')
                continue
            try:
                vol = resolve_volume(r['id'], volume, runner.state)
                unreadable = []
                rows = preview_trials(vol, valid_accounts=known, unreadable=unreadable,
                                      blocked=destinations.trial_guard(r['id'], tasks))
            except OSError:
                issues.append(f'{label}：读取失败，请检查挂载和权限。')
                continue
            if unreadable:
                issues.append(f'{label}：有 {len(unreadable)} 个目录无法读取。')
            else:
                scanned.append(label)
            merged.extend({**item, 'root_id': r['id'], 'root_label': label} for item in rows)
        if not scanned and not issues:
            issues.append('没有可扫描的存储位置，请先配置存储。')
        merged.sort(key=lambda r: r['modified_at'], reverse=True)
        return dict(items=merged, issues=issues, scanned=scanned)

    async def maintain_history():
        await asyncio.to_thread(runner.prune_logs)
        app.state.notices.prune_old(max_age_days=load_retention(runner.state)['notice_retention_days'])

    async def dispatch_due():
        await asyncio.to_thread(catalog.dispatch_once, dispatch_enabled=True)

    async def periodically(stop, seconds, operation):
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=seconds)
                return
            except TimeoutError:
                pass
            try:
                await operation()
            except Exception:
                logging.getLogger(__name__).exception('Periodic %s failed', operation.__name__)

    @asynccontextmanager
    async def lifespan(app):
        # Keep the single-owner ledger on the ASGI loop.
        app.state.notices = (notice_factory(admin) if notice_factory else
                             Notices(root/'notices.db', clock, None, admin=admin, ingress=ingress if ingress and ingress.origin else None))
        app.state.smtp = SMTPSettings(root,admin,smtp_key,smtp_prepare,
                                          app.state.notices if notice_factory is None else None)
        observer=RuntimeNotices(runner,catalog,app.state.notices,
                                None if notice_factory else app.state.smtp.refresh)
        app.state.observer=observer
        try:
            async with app.state.notices.background_delivery(), observer.running():
                stop = asyncio.Event()
                workers = [asyncio.create_task(periodically(stop, HISTORY_MAINTENANCE_SECONDS, maintain_history))]
                if enable_scheduler:
                    workers.append(asyncio.create_task(periodically(stop, 30, dispatch_due)))
                try:
                    yield
                finally:
                    stop.set()
                    await asyncio.gather(*workers)
                    with runner.lock:
                        if runner.current:
                            runner.cancel(runner.current.id)
                    while runner.current:
                        await asyncio.sleep(.1)
        finally:
            app.state.notices.close()
            runner.close()

    app = FastAPI(openapi_url=None, lifespan=lifespan)

    @app.middleware('http')
    async def protect(req: Request, call_next):
        if gateway_origin is not None:
            if not admin.authorize(req):
                return JSONResponse({},403)
            origin_ok = req.method != 'POST' or admin.accepts_origin(req)
        elif ingress:
            if not ingress.accepts(req):
                return JSONResponse({},403)
            origin_ok = req.headers.getlist('origin') == [ingress.origin]
        else:
            if not allow_http and req.url.scheme != 'https' and req.url.hostname not in ('localhost','127.0.0.1','::1'):
                return JSONResponse({},403)
            origin_ok = req.headers.getlist('origin') == [f'{req.url.scheme}://{req.url.netloc}']
        if req.url.query or req.method == 'POST' and (
                not origin_ok or req.headers.getlist('x-photojetty') != ['1']
                or req.headers.getlist('content-type') != ['application/json']):
            return JSONResponse({},403)
        if req.method == 'POST':
            length = req.headers.get('content-length','')
            # A full batch includes 100 directory revisions plus root IDs and names.
            limit = 16384 if req.scope['path'] == '/api/trial-cleanup' else 8192
            if not length.isdecimal() or len(length)>5 or int(length)>limit:
                return JSONResponse({},413)
        res = await call_next(req)
        res.headers['Cache-Control'] = 'no-store'
        ancestors = "'self'" if gateway_origin is not None else "'none'"
        res.headers['Content-Security-Policy'] = f"default-src 'self'; img-src 'self' data:; frame-ancestors {ancestors}; object-src 'none'; base-uri 'none'"
        res.headers['X-Content-Type-Options'] = 'nosniff'
        return res

    @app.exception_handler(Exception)
    async def failure(req, exc):
        return JSONResponse({},500)

    @app.get('/api/state')
    def state(req: Request):
        if not admin.valid(identity(req)):
            return dict(login=False, initialized=admin.file.is_file())
        with runner.lock:
            roots_list = list_roots(volume, runner.state, archive_label)
            if getattr(volume, 'is_placeholder', False):
                storage = any(r['permission']['ok'] for r in roots_list)
            else:
                try:
                    volume.check()
                    storage = True
                except OSError:
                    storage = False
            recent=runner.history(limit=51)
            history=recent[:50]
            latest_backup=next((r for r in history if r['action']=='backup'), None)
            if not latest_backup and len(recent)>50:
                latest_backup=next(iter(runner.history(action='backup',limit=1)),None)
            def attach_discovery(desc, plan):
                snap = plan.config.read()
                if snap.task:
                    desc['pendingImports'] = backup_conflicts.pending_imports(runner.db,plan.task_id,snap.task)
                    scope = (plan.task_id,snap.task.identity,backup_conflicts.destination(snap.task))
                    # Read the revision before the counts so a concurrent engine
                    # commit cannot be missed by the next poll.
                    desc['conflictRevision'] = conflict_workspace.view_revision(runner.db,scope)
                    workspace_counts = conflict_workspace.view_counts(runner.db,scope)
                    desc['hiddenImports'] = workspace_counts['hidden']
                    desc['manualConflictCount'] = workspace_counts['manual']
                    desc['fileQueueCount'] = workspace_counts['queue']
                    desc['cleanupPending'] = workspace_counts['cleanup_pending']
                    desc['conflictCount'] = backup_conflicts.count(runner.db,plan.task_id,snap.task)
                    desc['taskConflictCount'] = backup_conflicts.count_view(runner.db,plan.task_id,snap.task,backup_conflicts.TASK_VISIBLE)
                    desc['conflictHistory'] = backup_conflicts.count_view(runner.db,plan.task_id,snap.task,backup_conflicts.HISTORY)
                    desc['queuedVerification'] = backup_conflicts.count_view(runner.db,plan.task_id,snap.task,backup_conflicts.QUEUED)
                    desc['discovery'] = discovery_cache.get(snap.task.identity)
                else:
                    desc['discovery'] = None
                return desc
            primary_desc = attach_discovery(catalog.describe(catalog.lookup('primary'),history=history),
                                            catalog.lookup('primary'))
            others_desc = {key:attach_discovery(catalog.describe(plan,history=history), plan)
                           for key,plan in catalog.items.items() if key!='primary'}
            roots_map = {
                r['id']: {
                    'label': r['label'],
                    'host_path': r['host_path'],
                    'ok': bool(r['permission']['ok']),
                    'writable': bool(r['permission'].get('writable', False)),
                    'needs_rebind': bool(r['permission'].get('needs_rebind', False)),
                    'free_bytes': int(r['permission'].get('free_bytes', 0)),
                    'total_bytes': int(r['permission'].get('total_bytes', 0)),
                    'reason': r['permission'].get('reason'),
                }
                for r in roots_list
            }
            return dict(login=True,
                        appVersion=getattr(deployment, 'APP_VERSION', '1.1.0'),
                        nativeHost=bool(getattr(deployment, 'NATIVE_HOST', False)),
                        fnosStore=deployment.FNOS_STORE,
                        noDefaultShare=bool(getattr(deployment, 'NO_DEFAULT_SHARE', False)),
                        boundedRetryAvailable=task_config.BOUNDED_RETRY_AVAILABLE,
                        jpegPatchAvailable=task_config.JPEG_PATCH_AVAILABLE,
                        archiveLabel=archive_label,
                        archiveRoots=roots_map,
                        retention=load_retention(runner.state),
                        schedulerEnabled=bool(enable_scheduler),
                        smtpTransportEnabled=smtp_prepare is not None,
                        manual=manual, storage=storage, writeBlocked=runner.write_blocked,
                        mountsSyncError=(runner.state / 'mounts-sync-error.txt').is_file(),
                        cleanupRecoveryCount=backup_conflicts.recovery_count(runner.db),
                        cleanupRecoveryRevision=backup_conflicts.recovery_revision(runner.db),
                        **primary_desc,
                        others=others_desc,
                        active=runner.status() if runner.current else None, history=history,
                        historyMore=len(recent)>50, latestBackup=latest_backup)

    @app.post('/api/{op}')
    async def change(op: str, req: Request):
        if gateway_origin is not None and op in ('login','logout'):
            raise HTTPException(404)
        token = identity(req)
        if op != 'login' and not admin.valid(token):
            raise HTTPException(401)
        try:
            data = await req.json()
            if op=='cleanup-recovery-list':
                if (not isinstance(data,dict) or set(data)!={'before'} or
                        (data['before'] is not None and
                         (type(data['before']) is not int or not 0<data['before']<2**63))):
                    raise ValueError
                with runner.lock:
                    page=backup_conflicts.recovery_records(runner.db,data['before'])
                for row in page:
                    row['task_alias']=task_alias(row['task_id'])
                return dict(rows=page[:20],more=len(page)>20)
            if op=='cleanup-recovery-ack':
                if (not isinstance(data,dict) or set(data) not in ({'id','run'}, {'id','run','revision'})
                        or ('revision' in data and not conflict_workspace.valid_revision(data['revision']))
                        or type(data['id']) is not int or not 0<data['id']<2**63
                        or not isinstance(data['run'],str)):
                    raise ValueError
                with runner.lock:
                    if not backup_conflicts.acknowledge_recovery(runner.db,data['id'],data['run'],revision=data.get('revision')):
                        raise Conflict
                return {}
            if op in conflict_workspace.OPS:
                return conflict_workspace.dispatch(op,data,runner,catalog)
            if op=='conflict-list':
                if (not isinstance(data,dict) or set(data)-{'imports','history','queued','exclude_recovery'}!={'task_id','version','before'}
                        or any(type(data.get(k,False)) is not bool for k in ('imports','history','queued','exclude_recovery'))
                        or sum(data.get(k,False) for k in ('imports','history','queued')) > 1
                        or not all(isinstance(data[k],str) for k in ('task_id','version'))
                        or (data['before'] is not None and
                            (type(data['before']) is not int or not 0<data['before']<2**63))):
                    raise ValueError
                with runner.lock:
                    snap=catalog.lookup(data['task_id']).config.read()
                    if not snap.task or snap.version!=data['version']:
                        raise Conflict
                    page=backup_conflicts.records(runner.db,data['task_id'],snap.task,data['before'],
                        imports=data.get('imports',False),history=data.get('history',False),
                        queued=data.get('queued',False),exclude_recovery=data.get('exclude_recovery',False))
                    result=dict(rows=page[:20],more=len(page)>20)
                    if data['before'] is None and not any(data.get(k) for k in ('imports','history','queued')):
                        scope=(data['task_id'],snap.task.identity,backup_conflicts.destination(snap.task))
                        with runner.db:
                            runner.db.execute('BEGIN')
                            plan=conflict_workspace.verification_plan(runner.db,scope,backup_conflicts.task_settings(snap.task))
                        if plan:
                            result['verify_all']=plan
                    return result
            if op in ('conflict-batch','conflict-clear','dismiss-imports','conflict-verify-all'):
                fields={'task_id','version'} | ({'items','choice'} if op=='conflict-batch' else {'through','count','revision'} if op=='conflict-verify-all' else {'through','count'} if op=='dismiss-imports' else set())
                if not isinstance(data,dict) or set(data)!=fields or not all(isinstance(data[k],str) for k in ('task_id','version')):
                    raise ValueError
                with runner.lock, runner.db:
                    snap=catalog.lookup(data['task_id']).config.read()
                    if not snap.task or snap.version!=data['version']:
                        raise Conflict
                    runner.db.execute('BEGIN IMMEDIATE')
                    task=snap.task
                    scope=(data['task_id'],task.identity,backup_conflicts.destination(task))
                    if op=='conflict-verify-all':
                        if any(type(data[k]) is not int or not 0<data[k]<2**63 for k in ('through','count')):
                            raise ValueError
                        if (not conflict_workspace.valid_revision(data['revision'])
                                or conflict_workspace.view_revision(runner.db,scope)!=data['revision']):
                            raise Conflict('核验范围已变化，请重新读取。')
                        candidates=backup_conflicts.verification_candidates(runner.db,scope,backup_conflicts.task_settings(task),data['through'])
                        if len(candidates)!=data['count'] or candidates[-1]!=data['through']:
                            raise Conflict
                        backup_conflicts.queue_verification(runner.db,scope,candidates,runner.current.id if runner.current else None)
                        return dict(updated=len(candidates))
                    if op=='dismiss-imports':
                        if any(type(data[k])!=int or not 0<data[k]<2**63 for k in ('through','count')):
                            raise ValueError
                        cleared=backup_conflicts.dismiss_imports(runner.db,scope,data['through'])
                        if cleared!=data['count']:
                            raise Conflict
                        return dict(cleared=cleared)
                    if op=='conflict-clear':
                        return dict(cleared=backup_conflicts.clear_history(runner.db,scope=scope))
                    items=data['items']
                    if (not isinstance(items,list) or not 1<=len(items)<=100
                            or data['choice'] not in ('keep','save','open','retry','verify')
                            or (data['choice']=='retry' and len(items)!=1)):
                        raise ValueError
                    for entry in items:
                        if (not isinstance(entry,dict) or set(entry) not in ({'id','run','decision'},{'id','run','decision','revision'}) or type(entry['id'])!=int
                                or not all(isinstance(entry[k],str) for k in ('run','decision'))):
                            raise ValueError
                        if (('revision' in entry or data['choice']=='retry')
                                and not conflict_workspace.valid_revision(entry.get('revision'))):
                            raise Conflict('请重新读取清理记录后确认。')
                        old=runner.db.execute('SELECT decision FROM backup_conflict WHERE id=?',(entry['id'],)).fetchone()
                        if not old or old[0]!=entry['decision'] or not backup_conflicts.select_action(
                                runner.db,data['task_id'],task,entry['id'],entry['run'],data['choice'],
                                active_run=runner.current.id if runner.current else None,revision=entry.get('revision')):
                            raise Conflict
                    return dict(updated=len(items))
            if op=='conflict-decision':
                if (not isinstance(data,dict) or set(data) not in (
                        {'task_id','version','id','run','keep'}, {'task_id','version','id','run','choice'},
                        {'task_id','version','id','run','choice','revision'})
                        or type(data['id']) is not int or not all(
                            isinstance(data[k],str) for k in ('task_id','version','run'))):
                    raise ValueError
                if 'keep' in data:
                    if type(data['keep']) is not bool:
                        raise ValueError
                    choice = 'keep' if data['keep'] else 'open'
                else:
                    choice = data['choice']
                if ((choice in ('retry','allow-delete') or 'revision' in data)
                        and not conflict_workspace.valid_revision(data.get('revision'))):
                    raise Conflict('请重新读取清理记录后确认。')
                with runner.lock, runner.db:
                    runner.db.execute('BEGIN IMMEDIATE')
                    snap=catalog.lookup(data['task_id']).config.read()
                    if not snap.task or snap.version!=data['version'] or not backup_conflicts.select_action(
                            runner.db,data['task_id'],snap.task,data['id'],data['run'],choice,
                            active_run=runner.current.id if runner.current else None,revision=data.get('revision')):
                        raise Conflict
                return {}
            if op=='storage-check':
                if data!={}:
                    raise ValueError
                roots = list_roots(volume, runner.state, archive_label)
                if getattr(volume, 'is_placeholder', False):
                    ok = False
                    for r in roots:
                        if r['permission']['ok']:
                            runner.record_root_verified(r['id'])
                            ok = True
                    if ok:
                        app.state.observer.check()
                else:
                    ok = runner.check_storage()
                    for r in roots:
                        if r['id'] != 'default' and r['permission']['ok']:
                            runner.record_root_verified(r['id'])
                    app.state.observer.check()
                return dict(ok=ok, roots=roots)
            if op == 'rebind-root':
                if not isinstance(data, dict) or set(data) != {'root_id'}:
                    raise ValueError
                root_id = data['root_id']
                if not isinstance(root_id, str) or not ROOT_ID.fullmatch(root_id):
                    raise ValueError
                target_vol = resolve_volume(root_id, volume, runner.state)
                if not isinstance(target_vol, AuthorizedVolume):
                    raise ValueError
                with runner.lock:
                    target_vol.rebind_root()
                    runner.record_root_verified(root_id)
                app.state.observer.check()
                return {'ok': True, 'roots': list_roots(volume, runner.state, archive_label)}
            if op == 'update-check':
                if deployment.FNOS_STORE:
                    raise HTTPException(404, '请通过飞牛应用中心检查更新')
                if not isinstance(data, dict) or data.keys() - {'force'}:
                    raise ValueError
                force = data.get('force', False)
                if not isinstance(force, bool):
                    raise ValueError
                return await asyncio.to_thread(
                    check_latest_release,
                    getattr(deployment, 'APP_VERSION', '1.1.0'),
                    force=force,
                )
            if op.startswith('smtp-'):
                if not admin.valid(token):
                    raise HTTPException(401)
                result = app.state.smtp.handle(op,data,token)
                if op == 'smtp-test':
                    delivery = await app.state.notices.receipt(result)
                    err_hint = getattr(app.state.notices.send, 'last_error', None) if delivery == 'failed' else None
                    return dict(delivery=delivery, **({'error': err_hint} if err_hint else {}))
                if op == 'smtp-test-status' and isinstance(result, dict) and result.get('delivery') == 'failed':
                    err_hint = getattr(app.state.notices.send, 'last_error', None)
                    if err_hint:
                        return dict(result, error=err_hint)
                return result
            if op.startswith('notice-'):
                if notice_factory is None:
                    app.state.smtp.refresh()
                if not admin.valid(token):
                    raise HTTPException(401)
                result = notice_response(app.state.notices,op,data,token,catalog.account_targets)
                if op == 'notice-resend':
                    return dict(delivery=await app.state.notices.receipt(data['id']))
                return result
            if op == 'retention-read':
                if data != {}:
                    raise ValueError
                return load_retention(runner.state)
            if op == 'retention-save':
                if not isinstance(data, dict) or set(data) != {'expected', 'settings'}:
                    raise ValueError
                with runner.lock:
                    current = load_retention(runner.state)
                    if data['expected'] != current:
                        raise Conflict('保留设置已变化，请重新读取后再保存。')
                    saved = save_retention(runner.state, data['settings'])
                    try:
                        log_res = runner.prune_logs(max_age_days=saved['log_retention_days'])
                    except sqlite3.Error:
                        logging.getLogger(__name__).exception('Failed to read protected runs')
                        log_res = dict(logs_deleted=0, conflicts_deleted=0, events_deleted=0,
                                       cleanup_failed=['logs','conflicts','events'])
                    try:
                        notices_pruned = app.state.notices.prune_old(max_age_days=saved['notice_retention_days'])
                    except sqlite3.Error:
                        logging.getLogger(__name__).exception('Failed to prune notices')
                        log_res['cleanup_failed'].append('notices')
                        notices_pruned = 0
                    return {**saved, **log_res, 'notices_deleted': notices_pruned}
            if op == 'run-history':
                if not isinstance(data,dict) or set(data)!={'task_id','offset'}:
                    raise ValueError
                task_id, offset = data['task_id'], data['offset']
                if task_id is not None and (not isinstance(task_id,str) or not re.fullmatch(r'primary|[a-f0-9]{32}',task_id)):
                    raise ValueError
                if type(offset) is not int or not 0 <= offset < 2**63:
                    raise ValueError
                rows = runner.history(task_id=task_id, offset=offset, limit=51)
                return dict(rows=rows[:50],more=len(rows)>50)
            if op == 'run-logs':
                if not isinstance(data, dict) or data.keys() - {'run_id','category','after','limit','before'}:
                    raise ValueError
                run_id = data.get('run_id')
                if not isinstance(run_id, str) or not re.fullmatch(r'[a-f0-9]{24}|cleanup-[a-f0-9]{16}', run_id):
                    raise ValueError
                cat = data.get('category')
                if cat is not None and (not isinstance(cat, str) or cat not in LOG_CATEGORIES):
                    raise ValueError
                after = data.get('after', 0)
                limit = data.get('limit', 200)
                return runner.get_run_logs(run_id, category=cat, after=after, limit=limit, before=data.get('before'))
            if op == 'run-logs-clear':
                if not isinstance(data, dict) or data.keys() - {'run_id'}:
                    raise ValueError
                rid = data.get('run_id')
                if rid is not None and (not isinstance(rid, str) or not re.fullmatch(r'[a-f0-9]{24}|cleanup-[a-f0-9]{16}', rid)):
                    raise ValueError
                return runner.clear_run_logs(run_id=rid)
            if op == 'events-clear':
                if data != {}:
                    raise ValueError
                return runner.clear_events()
            if op == 'run-logs-export':
                if not isinstance(data, dict) or data.keys() - {'run_id','format'} or 'run_id' not in data:
                    raise ValueError
                run_id = data['run_id']
                if not isinstance(run_id, str) or not re.fullmatch(r'[a-f0-9]{24}|cleanup-[a-f0-9]{16}', run_id):
                    raise ValueError
                fmt = data.get('format', 'text')
                if fmt not in ('text', 'jsonl'):
                    raise ValueError
                ext = 'jsonl' if fmt == 'jsonl' else 'txt'
                mime = 'application/x-ndjson' if fmt == 'jsonl' else 'text/plain; charset=utf-8'
                chunks = runner.iter_run_logs_export(run_id, fmt=fmt)
                if not chunks:
                    raise HTTPException(404, '没有可导出的日志')
                return StreamingResponse(iter(chunks), media_type=mime,
                                         headers={'Content-Disposition': f'attachment; filename="photojetty-{run_id}.{ext}"'})
            if op == 'archive-dirs':
                if not isinstance(data, dict) or data.keys() - {'create', 'root'}:
                    raise ValueError
                req_root = data.get('root', 'default')
                if not isinstance(req_root, str) or (req_root != 'default' and not ROOT_ID.fullmatch(req_root)):
                    raise ValueError
                roots = list_roots(volume, runner.state, archive_label)
                if req_root == 'default' and not any(r['id'] == 'default' for r in roots):
                    if roots and 'create' not in data:
                        req_root = roots[0]['id']
                    elif not roots:
                        if 'create' in data:
                            raise ValueError
                        return {
                            'roots': [],
                            'currentRoot': '',
                            'rootLabel': '',
                            'rootPath': '',
                            'permission': {
                                'ok': False,
                                'writable': False,
                                'free_bytes': 0,
                                'total_bytes': 0,
                                'reason': '尚未授权任何 NAS 目录。请先前往飞牛「应用中心 → PhotoJetty → 应用权限」添加至少一个可读写的照片文件夹。',
                            },
                            'dirs': [],
                        }
                selected_meta = next((r for r in roots if r['id'] == req_root), None)
                if selected_meta is None:
                    if 'create' in data:
                        raise ValueError
                    return {
                        'roots': roots,
                        'currentRoot': req_root,
                        'rootLabel': '已移除的授权目录',
                        'rootPath': '',
                        'permission': {'ok': False, 'writable': False, 'free_bytes': 0, 'total_bytes': 0,
                                       'reason': '该授权目录已从飞牛应用权限移除或尚未重新挂载。'},
                        'dirs': [],
                    }
                try:
                    target_vol = resolve_volume(req_root, volume, runner.state)
                except OSError:
                    if 'create' in data:
                        raise
                    return {
                        'roots': roots,
                        'currentRoot': req_root,
                        'rootLabel': selected_meta['label'],
                        'rootPath': selected_meta['host_path'],
                        'permission': {**selected_meta['permission'], 'ok': False, 'writable': False,
                                       'reason': '当前目录不可访问，请重新检查挂载与权限。'},
                        'dirs': [],
                    }
                perm = selected_meta['permission']
                if not perm['ok'] and (not perm['writable'] or perm.get('needs_rebind')):
                    if 'create' in data:
                        raise OSError('readonly')
                    return {
                        'roots': roots,
                        'currentRoot': req_root,
                        'rootLabel': selected_meta['label'],
                        'rootPath': selected_meta['host_path'],
                        'permission': perm,
                        'dirs': [],
                    }
                root_fd = os.open(target_vol.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                try:
                    if 'create' in data:
                        folder_name = data['create']
                        if (not isinstance(folder_name, str) or not 1 <= len(folder_name) <= 64
                                or not re.fullmatch(r'[\w-][\w .-]*', folder_name)
                                or folder_name.endswith((' ', '.'))
                                or folder_name.startswith('.')
                                or re.fullmatch(r'trial-[0-9a-f]{24}', folder_name)):
                            raise ValueError
                        try:
                            os.mkdir(folder_name, mode=0o700, dir_fd=root_fd)
                        except FileExistsError:
                            info = os.stat(folder_name, dir_fd=root_fd, follow_symlinks=False)
                            if not stat.S_ISDIR(info.st_mode):
                                raise ValueError
                        else:
                            if req_root == 'default':
                                new_fd = os.open(folder_name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
                                try:
                                    marker_fd = os.open(
                                        '.photojetty-staging',
                                        os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                                        0o600,
                                        dir_fd=new_fd,
                                    )
                                    os.close(marker_fd)
                                finally:
                                    os.close(new_fd)
                    claimed = set()
                    try:
                        with runner.lock:
                            for t in catalog.tasks():
                                t_root = getattr(t, 'archive_root', None) or 'default'
                                if t_root == req_root:
                                    for f in task_config.task_folders(t):
                                        claimed.add(task_config.folder_key(f))
                    except Conflict:
                        pass
                    dirs = []
                    with os.scandir(root_fd) as entries:
                        for entry in entries:
                            if entry.name.startswith('.') or re.fullmatch(r'trial-[0-9a-f]{24}', entry.name):
                                continue
                            try:
                                info = entry.stat(follow_symlinks=False)
                            except OSError:
                                continue
                            if not stat.S_ISDIR(info.st_mode):
                                continue
                            fcount = 0
                            try:
                                cfd = os.open(entry.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root_fd)
                                try:
                                    with os.scandir(cfd) as sub:
                                        for s in sub:
                                            if s.name not in ('.owner', '.photojetty-staging'):
                                                fcount += 1
                                finally:
                                    os.close(cfd)
                            except OSError:
                                pass
                            dirs.append({
                                'name': entry.name,
                                'file_count': fcount,
                                'occupied': '.' in claimed or task_config.folder_key(entry.name) in claimed,
                            })
                    dirs.sort(key=lambda d: d['name'].casefold())
                    return {
                        'roots': roots,
                        'currentRoot': req_root,
                        'rootLabel': selected_meta['label'],
                        'rootPath': selected_meta['host_path'],
                        'rootOccupied': '.' in claimed,
                        'permission': perm,
                        'dirs': dirs,
                    }
                finally:
                    os.close(root_fd)
            if op == 'trial-cleanup-preview':
                if data != {}:
                    raise ValueError
                if scan_lock.locked():
                    raise Conflict('正在扫描试备份目录，请稍后重试。')
                async with scan_lock:
                    return await asyncio.to_thread(scan_trials)
            if op == 'trial-cleanup':
                # Bare names cannot identify the directory contents the user reviewed.
                if not isinstance(data, dict) or set(data) != {'items'}:
                    raise Conflict('请重新扫描试备份目录后再清理。')
                items = data['items']
                if not isinstance(items, list) or not 1 <= len(items) <= 100:
                    raise ValueError
                grouped: dict[str, dict[str, str]] = {}
                for entry in items:
                    if not isinstance(entry, dict) or set(entry) != {'root', 'name', 'revision'}:
                        raise ValueError
                    rid, name, revision = entry['root'], entry['name'], entry['revision']
                    if (not isinstance(rid, str) or (rid != 'default' and not ROOT_ID.fullmatch(rid))
                            or not isinstance(name, str) or not TRIAL_DIR.fullmatch(name)
                            or not isinstance(revision, str) or not re.fullmatch('[0-9a-f]{48}', revision)
                            or name in grouped.get(rid, {})):
                        raise ValueError
                    grouped.setdefault(rid, {})[name] = revision
                log_id = 'cleanup-' + secrets.token_hex(8)

                def _run_cleanup():
                    with runner.lock:
                        if runner.current:
                            raise Conflict
                        known_accounts = {r[0] for r in runner.db.execute('SELECT id FROM sessions').fetchall()}
                        tasks = list(catalog.tasks())
                        destinations = Destinations(runner.state, volume)
                        known_accounts.update(t.identity for t in tasks)
                        log_fn = lambda msg, level='info', category='delete': runner.record_op_log(
                            log_id, msg, level=level, category=category
                        )
                        removed = []
                        skipped = []
                        partial = []
                        failed_roots = []
                        freed_bytes = 0
                        freed_files = 0
                        for rid, revisions in grouped.items():
                            try:
                                vol = resolve_volume(rid, volume, runner.state)
                                res = cleanup_trials(
                                    vol,
                                    list(revisions),
                                    revisions=revisions,
                                    log_fn=log_fn,
                                    valid_accounts=known_accounts,
                                    blocked=destinations.trial_guard(rid, tasks),
                                )
                            except OSError:
                                failed_roots.append(dict(root_id=rid, count=len(revisions)))
                                skipped.extend(revisions)
                                log_fn(f'{rid} 无法访问，跳过 {len(revisions)} 个目录，请检查挂载和授权',
                                       level='warn')
                                continue
                            for item in res['removed']:
                                removed.append({**item, 'root_id': rid})
                            skipped.extend(res['skipped'])
                            partial.extend({**item, 'root_id': rid} for item in res['partial'])
                            freed_bytes += res['freed_bytes']
                            freed_files += res['freed_files']
                        return {
                            'removed': removed,
                            'skipped': skipped,
                            'partial': partial,
                            'failed_roots': failed_roots,
                            'freed_bytes': freed_bytes,
                            'freed_files': freed_files,
                            'at': int(time.time()),
                            'log_run_id': log_id,
                        }

                return await asyncio.to_thread(_run_cleanup)
            if op == 'discover':
                if not isinstance(data, dict) or data.keys() - {'task_id'}:
                    raise ValueError
                tid = data.get('task_id', 'primary')
                if not isinstance(tid, str):
                    raise ValueError
                plans = catalog.lookup(tid)
                with runner.lock:
                    if runner.current:
                        raise Conflict
                    snap = plans.config.read()
                    if not snap.task or not runner.linked(snap.task):
                        raise Conflict
                    row = runner.db.execute(
                        'SELECT generation FROM sessions WHERE id=? AND needs_auth=0',
                        (snap.task.identity,),
                    ).fetchone()
                    if not row:
                        raise Conflict
                    source = runner.state / row[0]
                    if source.is_symlink() or not source.is_dir():
                        raise Conflict
                    task_obj = snap.task
                with tempfile.TemporaryDirectory(dir=runner.state) as work:
                    session = Path(work) / 'session'
                    shutil.copytree(source, session)
                    try:
                        found = await asyncio.to_thread(discover_account, task_obj, session)
                    except RuntimeError as exc:
                        return JSONResponse({'error': str(exc)}, 409)
                    except ValueError:
                        return JSONResponse({'error': 'invalid_response'}, 502)
                with runner.lock:
                    cached = discovery_cache.set(task_obj.identity, found['libraries'], found['albums'], found['diagnostics'])
                return cached
            if op == 'events-stream':
                return await event_stream(runner, data, lambda: admin.valid(token))
            if op in ('events','events-export'):
                return await asyncio.to_thread(event_response, runner, data, op=='events-export')
            if op == 'schedule-pause':
                if not isinstance(data, dict) or data.keys() - {'task_id', 'paused'} or 'paused' not in data:
                    raise ValueError
                paused = data['paused']
                tid = data.get('task_id', 'primary')
                if not isinstance(paused, bool) or not isinstance(tid, str):
                    raise ValueError
                plans = catalog.lookup(tid)
                with runner.lock:
                    if not plans.config.read().task:
                        raise Conflict
                    state_paused = plans.set_paused(paused)
                return {'paused': state_paused}
            notice_id=None
            if op=='start' and isinstance(data,dict) and 'notice_id' in data:
                notice_id=data.pop('notice_id')
                if data.get('action')!='auth' or type(notice_id) is not int or not 0<notice_id<2**53:
                    raise ValueError
            fields = {'schedule-sync':{'task_id','version'},'task-add':{'task','version','schedule'},
                      'login':{'password'}, 'logout':set(), 'preview':{'task'},
                      'task-delete':{'task_id','version','scope'},
                      'manual':{'version','folder'}, 'save':{'task','version'}, 'start':{'action','version'},
                      'answer':{'id','stage','value'}, 'cancel':{'id'}}
            if op in ('task-add','preview','save','start','manual') and isinstance(data,dict) and 'task_id' in data:
                fields[op].add('task_id')
            if op in ('preview','save') and isinstance(data,dict) and 'schedule' in data:
                fields[op].add('schedule')
            if op=='preview' and isinstance(data,dict) and data.get('intent')=='add' and 'schedule' in data:
                fields[op].add('intent')
            if (not isinstance(data,dict) or set(data) != fields.get(op)
                    or any(not isinstance(v,dict if k in ('task','schedule') else str) for k,v in data.items())):
                raise ValueError
            plans=catalog.lookup(data.get('task_id','primary'))
            config=plans.config
            if op == 'login':
                try:
                    key = await asyncio.to_thread(admin.login, data['password'])
                except BlockingIOError:
                    raise HTTPException(429)
                if not key:
                    raise HTTPException(401)
                res = JSONResponse({})
                res.set_cookie('pj',key,httponly=True,secure=ingress is not None or req.url.scheme=='https',samesite='strict')
                return res
            if op == 'logout':
                admin.logout(token)
                res = JSONResponse({})
                res.delete_cookie('pj',secure=ingress is not None or req.url.scheme=='https',
                                  httponly=True,samesite='strict')
                return res
            if op == 'preview':
                with runner.lock:
                    snap=config.read()
                    adding=data.get('intent')=='add'
                    if adding and (snap.repair or not snap.task):
                        raise Conflict
                    task=plans.draft(data,snap)
                    scope, adv_options = preview_options(task)
                    target_root_id = task.archive_root or 'default'
                    roots_now = list_roots(volume, runner.state, archive_label)
                    root_meta = next((r for r in roots_now if r['id'] == target_root_id), None)
                    root_prefix = root_meta['host_path'] if root_meta else (f'/mnt/nas/{task.archive_root}' if task.archive_root else '/archive')
                    preview_path = (
                        f'{root_prefix.rstrip("/")}/IMG_0001.HEIC'
                        if task.folder == '.'
                        else f'{root_prefix.rstrip("/")}/{task.folder}/IMG_0001.HEIC'
                    )
                    overlap = catalog.destination_conflict(task,None if adding else plans.task_id)
                    return dict(path=preview_path,destinationConflict=overlap,
                                current_folder=bool(
                                    snap.task
                                    and (getattr(snap.task, 'archive_root', None) or 'default') == (task.archive_root or 'default')
                                    and task_config.folder_key(task.folder) == task_config.folder_key(snap.task.folder)
                                ),
                                videos=task.videos,occupied=bool(overlap),
                                directory_conflict=plans.directory_conflict(task,snap),
                                folders=list(task_config.task_folders(task)),
                                scope=scope,
                                advanced_options=adv_options,
                                schedule=plans.describe(task,snap,adding=adding))
            with runner.lock:
                if op == 'answer':
                    runner.answer(data['id'],data['stage'],data['value'])
                elif op == 'cancel':
                    if not runner.current or runner.current.id!=data['id'] or not runner.cancel(data['id']):
                        raise Conflict
                elif runner.current:
                    raise Conflict
                elif op == 'task-delete':
                    if runner.write_blocked:
                        raise Conflict('当前无法安全写入状态，请先处理存储故障。')
                    if data['scope'] not in ('task', 'account'):
                        raise ValueError
                    pending = catalog.delete(plans, data['version'], remove_account=data['scope'] == 'account')
                    return {'cleanup_pending': True} if pending else {}
                elif op=='schedule-sync':
                    plans.retry_sync(data['version'])
                elif op in ('save','task-add'):
                    old_task = config.read().task if op == 'save' else None
                    key=catalog.save(plans,data,add=op=='task-add')
                    if op == 'task-add':
                        return dict(id=key)
                    saved_task = config.read().task
                    _migrate_owner_marker(old_task, saved_task, volume, runner.state)
                    return {}
                elif op in ('start','manual'):
                    snap = config.read()
                    if not snap.task or snap.version != data['version']:
                        raise Conflict
                    if overlap := catalog.destination_conflict(snap.task,plans.task_id):
                        raise Conflict(overlap)
                    if op == 'manual':
                        if not manual:
                            raise HTTPException(403)
                        if data['folder'] != snap.task.folder:
                            raise Conflict
                        action = 'backup'
                    else:
                        action = data['action']
                        if action not in ('auth','sample','xmp_only','list_names'):
                            raise HTTPException(403)
                    # A replaced session can invalidate the link without changing the TOML.
                    if notice_id is not None:
                        rows=app.state.notices.records(event=notice_id,account_target=catalog.account_targets)
                        target=dict(id=plans.task_id,version=snap.version)
                        if not rows or target not in rows[0].get('targets',[]):
                            raise Conflict
                    if action != 'auth' and not runner.linked(snap.task):
                        raise Conflict
                    return dict(id=runner.start(snap.task,action,task_id=plans.task_id))
            return {}
        except Conflict as exc:
            raise HTTPException(409, str(exc) or None) from None
        except task_config.Invalid as exc:
            raise HTTPException(422, str(exc) or None) from None
        except BlockingIOError:
            raise HTTPException(409) from None
        except (ValueError,RecursionError):
            raise HTTPException(422) from None
        except ScheduleSyncFailed as exc:
            return JSONResponse({'error':'schedule_sync','id':exc.task_id},503)
        except LaunchFailed:
            return JSONResponse({"error":"launch_failed"},503)
        except (OSError,sqlite3.Error):
            raise HTTPException(503) from None

    if public:
        app.mount('/', StaticFiles(directory=public,html=True))
    return app


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument('--allow-manual-backup', action='store_true')
    parser.add_argument('--trusted-proxy', help='唯一受信任的直连反代 IP（内网或回环）')
    parser.add_argument('--external-origin', help='固定 HTTPS 来源，含非默认端口，不含尾斜杠')
    parser.add_argument('--gateway-origin', help='飞牛统一网关 auto 或固定 HTTPS 来源，仅监听私有 Unix Socket')
    parser.add_argument('--require-enrollment',action='store_true')
    parser.add_argument('--fnos-managed-key',action='store_true')
    parser.add_argument('--enable-scheduler',action='store_true')
    parser.add_argument('--enable-smtp',action='store_true')
    parser.add_argument('--standalone',action='store_true',help='通用 Docker 独立模式（不强制校验 /proc/self/mountinfo）')
    parser.add_argument('--allow-http',action='store_true',help='允许独立模式下通过局域网明文 HTTP 访问（仅限可信内网）')
    options = parser.parse_args()
    if options.allow_http and (not options.standalone or options.gateway_origin
                               or options.trusted_proxy or options.external_origin):
        parser.error('--allow-http requires --standalone without proxy or gateway mode')
    smtp_key=Path('/run/secrets/photojetty-smtp')
    if options.fnos_managed_key:
        if not options.gateway_origin:
            parser.error('managed key requires the fnOS gateway')
        from .smtp_vault import managed_key
        smtp_key=managed_key(smtp_key.parent)
    os.umask(0o077)
    state, archive_path = storage_paths()
    if getattr(deployment, 'NATIVE_HOST', False) and not options.fnos_managed_key:
        pkgetc_raw = os.environ.get('TRIM_PKGETC', '').strip()
        if pkgetc_raw:
            pkgetc_path = Path(pkgetc_raw)
            if not pkgetc_path.is_absolute():
                raise SystemExit('TRIM_PKGETC 必须为绝对路径')
            try:
                pkgetc = pkgetc_path.resolve(strict=True)
            except OSError:
                raise SystemExit('TRIM_PKGETC 路径不可用') from None
            state_resolved = state.resolve(strict=False)
            if (not pkgetc.is_dir() or pkgetc == state_resolved
                    or state_resolved in pkgetc.parents or pkgetc in state_resolved.parents):
                raise SystemExit('TRIM_PKGETC 路径不安全')
            smtp_key = pkgetc / 'photojetty-smtp'
        else:
            smtp_key = None
    if not os.getuid():
        raise SystemExit('需要非 root 用户与独立状态卷')
    lock = os.open(state,os.O_DIRECTORY | os.O_NOFOLLOW)
    if not options.standalone and not matches_mount(state, mount_id(lock)):
        os.close(lock)
        raise SystemExit('需要独立状态卷')
    try:
        fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('状态卷正被占用，请检查运行中的服务或等待登记完成') from None
    if options.require_enrollment:
        from .enroll import registered_archive
        archive=registered_archive(state,archive_path)
    elif archive_path is None:
        key = state / 'volume.key'
        archive = NoDefaultVolume(key.read_bytes() if key.is_file() else b'')
    else:
        key = state/'volume.key'
        archive = Volume(archive_path, key.read_bytes() if key.is_file() else b'',
                         require_mount=not options.standalone)
    engine = execute
    smtp_prepare = None
    if options.enable_smtp:
        from .smtp_transport import prepare_starttls
        smtp_prepare = prepare_starttls
    app = create(state,archive,engine=engine,public='public',manual=options.allow_manual_backup,
                 trusted_proxy=options.trusted_proxy,external_origin=options.external_origin,
                 gateway_origin=options.gateway_origin,
                 smtp_key=smtp_key, smtp_prepare=smtp_prepare,
                 enable_scheduler=options.enable_scheduler,
                 allow_http=options.allow_http)
    if options.gateway_origin is not None:
        with listener() as sock:
            server = uvicorn.Server(uvicorn.Config(app,proxy_headers=False,access_log=False,log_level='critical'))
            server.run(sockets=[sock])
    else:
        uvicorn.run(app,host='0.0.0.0',port=8080,access_log=False,proxy_headers=False,log_level='critical')

"""M1 single active operation. Only the current challenge lives in memory."""
from contextlib import ExitStack
import json
import logging
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from pathlib import Path

from . import backup_conflicts, scratch
from .backup_scope import coverage
from .config import task_folders
from .authorized_mounts import resolve_volume
from .volume import RootFault, TargetFault
from .events import EventLog, TERMINAL
from .retention import load_retention
from .run_logs import LEVELS, LogEvent, RunLogStore, parse_log_event
from .scheduler import check_destination, init_schedule, record_auth

_SESSION_DIR = re.compile(r'^[0-9a-f]{24}$')
_BACKUP_OK = ('completed', 'cleanup_pending')


def _observe_stats(job, message: str, level: str | None, *, event: LogEvent | None = None) -> None:
    stats = getattr(job, 'stats', None)
    if stats is None or not isinstance(message, str) or not message:
        return
    event = event or parse_log_event(message)
    action = event.action
    if action == 'total' and event.values:
        count, = event.values
        if stats['cloud_total'] is None or count > stats['cloud_total']:
            stats['cloud_total'] = count
    elif action in ('downloaded', 'skipped', 'deleted'):
        stats[action] += 1
    elif action == 'early_stop':
        stats['early_stopped'] = True
    if (level if level in LEVELS else event.level) == 'error':
        stats['errors'] += 1


def build_run_summary(
    task,
    action: str,
    status: str,
    stats: dict,
    started: int,
    finished: int,
    *,
    engine_summary: dict | None = None,
) -> dict | None:
    """Build a structured coverage summary describing what a run actually covered."""
    if action in ('auth', 'verify'):
        return None
    adv = getattr(task, 'advanced', None)
    reasons: list[str] = []
    if action == 'sample':
        reasons.append('试备份（最近 3 项）')
    elif action == 'xmp_only':
        reasons.append('仅写入 XMP')
    elif action == 'list_names':
        reasons.append('仅列出文件名')
    if not getattr(task, 'videos', True):
        reasons.append('仅静态照片（跳过视频与实况）')
    if adv is not None:
        if adv.recent:
            reasons.append(f'仅最近 {adv.recent} 项')
        if adv.until_found:
            reasons.append(f'连续 {adv.until_found} 个已存在提前停止')
        if adv.albums:
            reasons.append(f'仅 {len(adv.albums)} 个指定相册')
        if adv.library:
            reasons.append(f'指定图库：{adv.library}')
        if adv.created_after or adv.created_before:
            after = adv.created_after or '不限'
            before = adv.created_before or '不限'
            reasons.append(f'日期范围：{after} ~ {before}')
        if adv.skip_photos:
            reasons.append('跳过静态照片')
        if adv.skip_live_photos and getattr(task, 'videos', True):
            reasons.append('跳过实况照片')
        if adv.skip_screenshots:
            reasons.append('跳过截图')
        if adv.exclude_filename:
            reasons.append(f'排除规则 {len(adv.exclude_filename)} 条')
    early_stopped = bool(
        stats.get('early_stopped')
        or (isinstance(engine_summary, dict) and engine_summary.get('early_stopped'))
    )
    if early_stopped:
        reasons.append('触发提前停止')
    is_partial = bool(
        action != 'backup'
        or early_stopped
        or not getattr(task, 'videos', True)
        or (
            adv is not None
            and (
                adv.recent
                or adv.until_found
                or adv.albums
                or adv.library
                or adv.created_after
                or adv.created_before
                or adv.skip_photos
                or (adv.skip_live_photos and getattr(task, 'videos', True))
                or adv.skip_screenshots
                or adv.exclude_filename
            )
        )
    )
    enumerated = status in (*_BACKUP_OK, 'empty', 'pending_verification') or (
        status == 'incomplete' and (engine_summary or {}).get('listing_complete') is True
    )
    if not enumerated:
        scope, scope_label = 'incomplete', '未完整遍历'
    elif is_partial:
        scope, scope_label = 'partial', '局部范围'
    else:
        scope, scope_label = 'full', '全量遍历'
    if isinstance(engine_summary, dict):
        assets_scanned = int(engine_summary.get('assets_scanned', 0))
        downloaded = int(engine_summary.get('assets_downloaded', 0))
        existing = int(engine_summary.get('assets_existing', 0))
        filtered = int(engine_summary.get('assets_filtered', 0))
        failed_assets = int(engine_summary.get('assets_failed', 0))
        files_downloaded = int(engine_summary.get('files_downloaded', downloaded))
        cloud_total = stats.get('cloud_total')
        if cloud_total is None or assets_scanned > int(cloud_total):
            cloud_total = assets_scanned
        skipped = existing + filtered
    else:
        cloud_total = stats.get('cloud_total')
        downloaded = int(stats.get('downloaded', 0))
        skipped = int(stats.get('skipped', 0))
        failed_assets = 0
        files_downloaded = downloaded
        if (
            cloud_total is not None
            and status in ('completed', 'empty')
            and not early_stopped
            and action in ('backup', 'sample')
        ):
            skipped = max(skipped, max(0, int(cloud_total) - downloaded))
    deleted = int(stats.get('deleted', 0))
    if isinstance(engine_summary, dict):
        if 'files_deleted' in engine_summary:
            deleted = max(deleted, int(engine_summary.get('files_deleted', 0)))
    result = {
        'scope': scope,
        'scope_label': scope_label,
        'scope_reasons': reasons,
        'cloud_total': cloud_total,
        'downloaded': downloaded,
        'files_downloaded': files_downloaded,
        'skipped': skipped,
        'failed_assets': failed_assets,
        'deleted': deleted,
        'quarantined': int((engine_summary or {}).get('files_quarantined', 0)),
        'cleanup_held': int((engine_summary or {}).get('cleanup_held', 0)),
        'errors': int(stats.get('errors', 0)),
        'duration_sec': max(0, int(finished) - int(started)),
        'completed_traversal': scope != 'incomplete',
    }
    if engine_summary and engine_summary.get('cleanup_notice'):
        result['cleanup_notice'] = engine_summary['cleanup_notice']
    if engine_summary and engine_summary.get('assets_pending_import'):
        result['pending_import'] = int(engine_summary['assets_pending_import'])
    if engine_summary and engine_summary.get('conflicts'):
        result['conflict_count'] = len(engine_summary['conflicts'])
    return result


def _decode_run(row) -> dict:
    item = dict(row)
    raw = item.get('summary')
    if isinstance(raw, str) and raw:
        try:
            item['summary'] = json.loads(raw)
        except ValueError:
            item['summary'] = None
    elif not isinstance(raw, dict):
        item['summary'] = None
    if isinstance(item.get('summary'),dict) and 'conflicts' in item['summary']:
        item['summary']['conflict_count'] = len(item['summary'].pop('conflicts'))
    return item


_STORAGE_FAULT_MSG = {
    'mount': '授权目录未挂载进容器，升级后需重建 Docker 容器',
    'readonly': '目录只读或无写权限',
    'full': '剩余空间不足 512 MB',
    'target_readonly': '目录只读或无写权限',
    'target_not_empty': '目标目录非空且无归属标记，请换一个空目录',
    'target_guard': '目标目录归属或符号链接校验失败',
}


class LaunchFailed(OSError):
    """No worker was started for this recorded run."""


class Stop(Exception):
    def __init__(self, status):
        self.status = status


class StreamExhausted(Stop):
    def __init__(self):
        super().__init__('failed')


class EngineDeadline(Stop):
    def __init__(self):
        super().__init__('timeout')


class Job:
    def __init__(self, action, account, task_id=None, region=None, *, scheduled=False):
        self.task_id,self.region = task_id,region
        self.account = account
        self.id = secrets.token_hex(12)
        self.action = action
        self.scheduled = scheduled
        self.stage = 'running'
        self.started = int(time.time())
        self.cv = threading.Condition()
        self.cancelled = False
        self.secret = None
        self.guard = lambda: None
        self.files = None
        self.engine_summary = None
        self.stats = {
            'downloaded': 0,
            'skipped': 0,
            'deleted': 0,
            'errors': 0,
            'cloud_total': None,
            'early_stopped': False,
        }
        self.emit = lambda code: None
        self.log = lambda message, level=None, category=None: None

    def check(self):
        if self.cancelled:
            raise Stop('cancelled')
        self.guard()

    def ask(self, stage):
        with self.cv:
            self.check()
            self.stage = stage
            if not self.cv.wait_for(lambda: self.secret is not None or self.cancelled, 120):
                raise Stop('timeout')
            self.check()
            value, self.secret = self.secret, None
            return value


class Runner:
    def __init__(self, state: Path, volume, engine, *, schedule_clock=None):
        self.schedule_clock = schedule_clock
        self.on_terminal = None
        self.state, self.volume, self.engine = state, volume, engine
        self.lock = threading.RLock()
        self.current = None
        self.write_blocked = False
        self.db = sqlite3.connect(state/'runtime.db', check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS runs(
                id TEXT PRIMARY KEY, action TEXT, started INTEGER, stage TEXT, files INTEGER);
            CREATE TABLE IF NOT EXISTS volume_observation(
                seq INTEGER PRIMARY KEY AUTOINCREMENT, reason TEXT NOT NULL, account_id TEXT);
            CREATE TABLE IF NOT EXISTS backup_verified(
                account TEXT, task_id TEXT, root TEXT, folders TEXT, at INTEGER NOT NULL,
                PRIMARY KEY(account,task_id,root,folders));
            CREATE TABLE IF NOT EXISTS sessions(
                id TEXT PRIMARY KEY, generation TEXT, refreshed INTEGER, needs_auth INTEGER);
        """)
        scratch.init(self.db)
        backup_conflicts.init(self.db)
        run_cols = {row[1] for row in self.db.execute('PRAGMA table_info(runs)')}
        if 'summary' not in run_cols:
            self.db.execute('ALTER TABLE runs ADD COLUMN summary TEXT')
        columns={row[1] for row in self.db.execute('PRAGMA table_info(volume_observation)')}
        if 'task_id' not in columns:
            self.db.execute('ALTER TABLE volume_observation ADD COLUMN task_id TEXT')
        if 'occurred' not in columns:
            self.db.execute('ALTER TABLE volume_observation ADD COLUMN occurred INTEGER')
        if 'destination' not in columns:
            self.db.execute('ALTER TABLE volume_observation ADD COLUMN destination TEXT')
        if 'run_id' not in columns:
            self.db.execute('ALTER TABLE volume_observation ADD COLUMN run_id TEXT')
        if 'root_id' not in columns:
            self.db.execute('ALTER TABLE volume_observation ADD COLUMN root_id TEXT')
        if 'coverage' not in columns:
            self.db.execute('ALTER TABLE volume_observation ADD COLUMN coverage TEXT')
        if 'coverage' not in run_cols:
            self.db.execute('ALTER TABLE runs ADD COLUMN coverage TEXT')
        if 'coverage' not in {r[1] for r in self.db.execute('PRAGMA table_info(backup_verified)')}:
            self.db.execute('ALTER TABLE backup_verified ADD COLUMN coverage TEXT')
        pk = [r[1] for r in self.db.execute('PRAGMA table_info(backup_verified)') if r[5]]
        if 'coverage' not in pk:
            with self.db:
                self.db.execute('BEGIN IMMEDIATE')
                self.db.execute('ALTER TABLE backup_verified RENAME TO backup_verified_old')
                self.db.execute("""CREATE TABLE backup_verified(account TEXT, task_id TEXT, root TEXT,
                    folders TEXT, at INTEGER NOT NULL, coverage TEXT,
                    PRIMARY KEY(account,task_id,root,folders,coverage))""")
                self.db.execute("""INSERT INTO backup_verified SELECT account,task_id,root,folders,at,coverage
                    FROM backup_verified_old""")
                self.db.execute('DROP TABLE backup_verified_old')
        init_schedule(self.db)
        # Upgrade sessions invalidated before the scheduler was connected.
        self.db.execute('INSERT OR IGNORE INTO schedule_pause SELECT id,? FROM sessions WHERE needs_auth=1',
                        (self._now(),))
        self.log = EventLog(self.db)
        self.logs_db = sqlite3.connect(state/'run_logs.db', check_same_thread=False, isolation_level=None)
        self.logs_db.row_factory = sqlite3.Row
        self.run_logs = RunLogStore(self.logs_db)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self.db.execute("""INSERT INTO volume_observation(reason,account_id,task_id,occurred,destination,run_id,coverage)
                SELECT 'unverified',e.account_id,e.task_id,?, 'interrupted',r.id,r.coverage FROM runs r JOIN run_events e
                ON r.id=e.run_id AND e.code='running' WHERE r.stage='running' AND r.action='backup'""",(self._now(),))
            self.db.execute("UPDATE runs SET stage='interrupted' WHERE stage='running'")
        self._prune_orphan_sessions()

    def _remove_session_dir(self, generation: str | None) -> bool:
        if not generation:
            return True
        if not _SESSION_DIR.fullmatch(generation):
            return False
        try:
            if self.db.execute('SELECT 1 FROM sessions WHERE generation=?', (generation,)).fetchone():
                return True
            path = self.state / generation
            if path.is_symlink():
                return False
            shutil.rmtree(path)
        except FileNotFoundError:
            return not path.exists()
        except (OSError, sqlite3.Error):
            return False
        return True

    def _prune_orphan_sessions(self) -> None:
        active = {row[0] for row in self.db.execute('SELECT generation FROM sessions').fetchall() if row[0]}
        try:
            entries = list(self.state.iterdir())
        except OSError:
            return
        for entry in entries:
            if _SESSION_DIR.fullmatch(entry.name) and entry.name not in active:
                if not entry.is_symlink() and entry.is_dir():
                    shutil.rmtree(entry, ignore_errors=True)

    def close(self):
        with self.lock:
            self.logs_db.close()
            self.db.close()

    def record_log(self, job, message, *, level=None, category=None):
        with self.lock:
            event = parse_log_event(str(message))
            _observe_stats(job, message, level, event=event)
            try:
                self.run_logs.append(job.id, message, level=level, category=category,
                                     email=job.account, event=event)
            except sqlite3.Error:
                pass

    def record_op_log(self, op_run_id, message, *, level=None, category=None, email=None):
        with self.lock:
            try:
                self.run_logs.append(op_run_id, message, level=level, category=category, email=email)
            except sqlite3.Error:
                pass

    def get_run_logs(self, run_id, *, category=None, after=0, limit=200, before=None):
        with self.lock:
            return self.run_logs.read(run_id, category=category, after=after, limit=limit, before=before)

    def _clear_run_data(self, run_id=None, *, archive_conflicts=False):
        with self.lock, self.db, self.logs_db:
            if self.current and (run_id is None or self.current.id == run_id):
                raise BlockingIOError
            self.db.execute('BEGIN IMMEDIATE')
            protected = self.log._protected_run_ids()
            if run_id in protected:
                raise BlockingIOError
            self.logs_db.execute('BEGIN IMMEDIATE')
            events_deleted = self.log.clear(run_id)
            logs_deleted = (self.run_logs.delete_run(run_id) if run_id is not None
                            else self.run_logs.clear(exclude=protected))
            if archive_conflicts:
                backup_conflicts.clear_history(self.db,run=run_id,exclude=protected)
            return logs_deleted, events_deleted, len(protected) if run_id is None else 0

    def clear_run_logs(self, run_id=None):
        logs, events, skipped = self._clear_run_data(run_id, archive_conflicts=True)
        return {'cleared': logs, 'events_cleared': events, 'protected_runs': skipped}

    def clear_events(self):
        logs, events, _ = self._clear_run_data()
        return {'cleared': events, 'logs_cleared': logs}

    def prune_logs(self, *, max_age_days=None):
        with self.lock:
            days = load_retention(self.state)['log_retention_days'] if max_age_days is None else max_age_days
            protected = self.log._protected_run_ids()
            if self.current:
                protected.add(self.current.id)
            result = dict(logs_deleted=0, conflicts_deleted=0, events_deleted=0, cleanup_failed=[])
            for key, prune in (
                ('logs', lambda: self.run_logs.prune_old(max_age_days=days, exclude=protected)),
                ('conflicts', lambda: backup_conflicts.prune_history(self.db, days, exclude=protected)),
                ('events', lambda: self.log.prune_old(max_age_days=days)),
            ):
                try:
                    result[key+'_deleted'] = prune()
                except sqlite3.Error:
                    logging.getLogger(__name__).exception('Failed to prune %s', key)
                    result['cleanup_failed'].append(key)
            return result

    def iter_run_logs_export(self, run_id, fmt='text'):
        with self.lock:
            return list(self.run_logs.iter_export(run_id, fmt=fmt))

    def events(self, **filters):
        with self.lock:
            return self.log.read(**filters)

    def event_catalog(self):
        with self.lock:
            return [dict(row) for row in self.db.execute("""
                SELECT run_id,account_id,task_id,action,at FROM run_events
                WHERE code='running' ORDER BY seq DESC LIMIT 100
            """)]

    def phase(self, job, code):
        with self.lock:
            if self.current is job:
                try:
                    self.log.phase(job, code)
                except sqlite3.Error:
                    # Abort through execute() so the process group drains first.
                    raise Stop('event_write_failed') from None

    def recent(self, task_id, account_id):
        with self.lock:
            return [_decode_run(r) for r in self.db.execute("""
                SELECT r.*, e.schedule_claim IS NOT NULL AS scheduled
                FROM run_events e JOIN runs r ON r.id=e.run_id
                WHERE e.task_id=? AND e.account_id=? AND e.code='running'
                ORDER BY e.seq DESC LIMIT 3
            """,(task_id,account_id))]

    def history(self, *, task_id=None, offset=0, limit=50, action=None):
        with self.lock:
            return [_decode_run(r) for r in self.db.execute("""
                SELECT r.*, e.task_id, e.account_id, e.schedule_claim IS NOT NULL AS scheduled
                FROM runs r
                LEFT JOIN run_events e ON e.run_id=r.id AND e.code='running'
                WHERE (? IS NULL OR e.task_id=?) AND (? IS NULL OR r.action=?)
                ORDER BY r.rowid DESC LIMIT ? OFFSET ?
            """, (task_id, task_id, action, action, limit, offset))]

    def status(self):
        with self.lock:
            if self.current:
                return dict(id=self.current.id, action=self.current.action, stage=self.current.stage,
                            cancelling=self.current.cancelled, started=self.current.started,
                            task_id=self.current.task_id, scheduled=self.current.scheduled,
                            account=self.current.account, region=self.current.region, progress=None)
            return next(iter(self.history()), {})

    def current_coverage(self, task):
        try:
            vol = resolve_volume(task.archive_root, self.volume, self.state)
            identity = vol.check() if vol is not None else None
        except OSError:
            identity = None
        return coverage(task, identity) if identity is not None else None

    def linked(self, task):
        with self.lock:
            return bool(task and self.db.execute(
                'SELECT 1 FROM sessions WHERE id=? AND needs_auth=0', (task.identity,)).fetchone())

    def start(self, task, action, *, task_id=None):
        if task_id is None and action=='backup':
            task_id='primary'
        return self._start(task,action,None,task_id)

    def start_scheduled(self, task, claim):
        if not isinstance(claim,str) or not claim.startswith('reserved:'):
            raise ValueError
        # Scheduler holds its config lock; never wait on an admin save
        # holding the runner lock and waiting for that same config.
        if not self.lock.acquire(blocking=False):
            raise BlockingIOError
        try:
            row=self.db.execute('SELECT task_id FROM schedule_state WHERE claim=? AND run_id IS NULL',
                                (claim,)).fetchone()
            if not row:
                raise BlockingIOError
            try:
                check_destination(self.state,row['task_id'],task,self.volume)
            except BlockingIOError:
                self.db.execute("""INSERT INTO volume_observation(reason,account_id,task_id,occurred,destination,coverage)
                    VALUES('not_started',?,?,?,'blocked',?)""",(task.identity,row['task_id'],self._now(), self.current_coverage(task)))
                raise
            return self._start(task,'backup',claim,task_id=row['task_id'])
        finally:
            self.lock.release()

    def _start(self, task, action, claim, task_id=None):
        if action not in ('auth', 'sample', 'backup', 'xmp_only', 'list_names'):
            raise ValueError
        with self.lock:
            if self.write_blocked:
                raise OSError("run ledger unavailable")
            if self.current:
                raise BlockingIOError
            job = Job(action, task.email, task_id, task.region, scheduled=claim is not None)
            try:
                self.log.start(job, task.identity, claim=claim)
            except sqlite3.Error:
                # RELEASE of the outer savepoint can fail with a live transaction.
                # Never expose a provisional run to the next request.
                try:
                    self.db.rollback()
                except sqlite3.Error:
                    self.write_blocked=True
                raise
            job.emit = lambda code: self.phase(job, code)
            job.log = lambda message, level=None, category=None: self.record_log(
                job, message, level=level, category=category)
            self.record_log(job, f'任务启动：action={action} region={task.region}', level='info', category='system')
            self.current = job
            try:
                threading.Thread(target=self.run, args=(task, job), daemon=False).start()
            except (RuntimeError,OSError):
                # The opening record and any schedule binding already committed.
                self._settle(task,job,'launch_failed',None)
                raise LaunchFailed('worker unavailable') from None
            return job.id

    def answer(self, key, stage, value):
        with self.lock:
            job = self.current
            if not job or job.id != key:
                raise ValueError
            with job.cv:
                if (stage not in ('password','code') or job.stage != stage or job.cancelled
                        or job.secret is not None or not value or len(value) > 512
                        or any(c in value for c in '\x00\r\n')
                        or stage == 'code' and not (value.isascii() and value.isdigit() and len(value)==6)):
                    raise ValueError
                job.secret = value
                job.stage = 'running'
                job.cv.notify()

    def cancel(self, key):
        with self.lock:
            job = self.current
            if not job or job.id != key:
                raise ValueError
            if job.stage=='completed':
                return False
            with job.cv:
                job.cancelled = True
                job.cv.notify()
            self.record_log(job, '收到用户取消请求，正在终止任务', level='warn', category='system')
            return True

    def _now(self):
        return self.schedule_clock.now if self.schedule_clock is not None else int(time.time())

    def _publish_session(self, account, generation):
        # The caller holds Runner.lock. A crash must not publish half a recovery.
        old_gen = None
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            prev = self.db.execute('SELECT generation FROM sessions WHERE id=?', (account,)).fetchone()
            old_gen = prev[0] if prev else None
            now = self._now()
            self.db.execute('INSERT OR REPLACE INTO sessions VALUES(?,?,?,0)',
                            (account, generation, now))
            record_auth(self.db, account, now, verified=True)
            self.db.execute("UPDATE runs SET stage='completed' WHERE id=?",(generation,))
        if old_gen and old_gen != generation:
            self._remove_session_dir(old_gen)

    def check_storage(self):
        with self.lock:
            try:
                self.volume.check()
            except OSError:
                return False
            self.db.execute("INSERT INTO volume_observation(reason,root_id) VALUES('verified','default')")
            return True

    def record_root_verified(self, root_id: str):
        if not root_id:
            return
        with self.lock:
            self.db.execute("INSERT INTO volume_observation(reason,root_id) VALUES('verified',?)", (root_id,))

    def run(self, task, job):
        fault=None
        status = 'failed'
        try:
            with tempfile.TemporaryDirectory(dir=self.state) as work:
                session = Path(work)/'session'
                if job.action == 'auth':
                    session.mkdir(mode=0o700)
                    self.engine(task, 'auth', session, job, None)
                    self.engine(task, 'verify', session, job, None)
                    with self.lock:
                        job.check()
                        staged=session.stat()
                        candidate=session.rename(self.state/job.id)
                        try:
                            self._publish_session(task.identity, job.id)
                        except Exception:
                            # Only return this run's unpublished directory to its
                            # temporary owner. On uncertain state leave it protected.
                            if (not self.db.in_transaction and
                                    not self.db.execute('SELECT 1 FROM sessions WHERE generation=?',
                                                        (job.id,)).fetchone() and
                                    os.path.samestat(staged,candidate.lstat())):
                                candidate.rename(session)
                            raise
                        job.stage = 'completed'
                else:
                    self.download(task, job, session)
            status = 'completed'
        except StreamExhausted:
            status='failed'
            fault='stream_exhausted'
        except EngineDeadline:
            status='timeout'
            if job.action in ('sample','backup'):
                fault='deadline'
        except Stop as error:
            status = error.status if isinstance(error.status,str) and error.status in TERMINAL else 'unknown'
            if status == 'incomplete' and job.action in ('backup','sample'):
                fault='incomplete'
        except RootFault as exc:
            fault=exc.reason
            status='storage_lost'
            self.record_log(
                job,
                f"存储检查失败：{_STORAGE_FAULT_MSG.get(exc.reason, exc.reason)}",
                level='error',
                category='error',
            )
        except TargetFault as exc:
            if job.action=='backup':
                fault=exc.reason
            status='storage_lost'
            self.record_log(
                job,
                f"存储检查失败：{_STORAGE_FAULT_MSG.get(exc.reason, exc.reason)}",
                level='error',
                category='error',
            )
        except OSError as exc:
            status = 'storage_lost'
            self.record_log(
                job,
                f"存储检查失败：系统 I/O 错误（errno={exc.errno}）",
                level='error',
                category='error',
            )
        except Exception as exc:
            status = 'failed'
            self.record_log(
                job,
                f'任务执行发生内部异常（{type(exc).__name__}）',
                level='error',
                category='error',
            )
        finally:
            with self.lock:
                # Serialize accepted cancellation with the final recovery decision.
                # Auth commits its session separately while holding this same lock.
                if job.cancelled and fault=='stream_exhausted':
                    status,fault='cancelled',None
                if job.cancelled and job.action!='auth' and status in (*_BACKUP_OK,'empty','pending_verification'):
                    status='cancelled'
                job.secret = None
                job.emit = None
                job.log = lambda *a, **kw: None
                if job.action != 'sample' or status != 'completed' or type(job.files) is not int or job.files <= 0:
                    job.files = None
                detail = f'任务结束：status={status}'
                if fault:
                    detail += f' fault={fault}'
                if job.files is not None:
                    detail += f' files={job.files}'
                nonfailure = status in (*_BACKUP_OK, 'empty', 'cancelled', 'pending_verification')
                self.record_log(job, detail, level='info' if nonfailure else 'error',
                                category='system' if nonfailure else 'error')
                try:
                    self.prune_logs()
                except sqlite3.Error:
                    logging.getLogger(__name__).exception('Failed to read protected runs')
                self._settle(task,job,status,fault)

    def _settle(self,task,job,status,fault):
        # Caller holds the Runner lock; no live worker can still touch files.
        if job.stage!='completed':
            try:
                self._finish(task,job,status,fault)
            except sqlite3.Error:
                # The worker has drained. Never replay it or publish recovery
                # if its terminal transaction failed.
                try:
                    if self.db.in_transaction:
                        raise
                    self.db.execute("""UPDATE runs SET stage='unknown',files=NULL
                                       WHERE id=? AND stage='running'""",(job.id,))
                except sqlite3.Error:
                    self.write_blocked=True
        self.current = None
        if self.on_terminal is not None:
            self.on_terminal()

    def _finish(self,task,job,status,fault):
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            # Never pause a schedule or notify expiry for a rolled-back run.
            if status == 'needs_auth' and job.action != 'auth':
                self.db.execute('UPDATE sessions SET needs_auth=1 WHERE id=?',
                                (task.identity,))
                record_auth(self.db, task.identity, self._now(), verified=False)
            if job.action == 'backup' and job.engine_summary and job.engine_summary.get('conflicts'):
                backup_conflicts.observe(self.db,job.task_id or 'primary',task,job.id,job.engine_summary['conflicts'])
            if job.action == 'backup':
                # Completeness concerns this configured scope, not proof of absence from iCloud.
                backup_conflicts.finish_scan(self.db,job.id,status,bool(
                    status in _BACKUP_OK and job.engine_summary
                    and job.engine_summary.get('inventory_complete') is True
                    and job.engine_summary.get('listing_complete') is True
                    and not job.engine_summary.get('assets_filtered')))
            summary = build_run_summary(
                task,
                job.action,
                status,
                job.stats,
                job.started,
                self._now(),
                engine_summary=job.engine_summary,
            )
            if job.action == 'backup' and summary is not None:
                # Inventory writers persist observations directly, without a summary array.
                count = backup_conflicts.run_count(self.db, job.id)
                if count or 'conflict_count' in summary:
                    summary['conflict_count'] = count
            self.db.execute(
                'UPDATE runs SET stage=?,files=?,summary=? WHERE id=?',
                (status, job.files, json.dumps(summary, ensure_ascii=False) if summary else None, job.id),
            )
            verified=(job.action=='backup' and status in _BACKUP_OK) or (
                job.action=='sample' and status in ('completed','empty'))
            scope = getattr(job,'coverage',None)
            if job.action == 'backup' and verified and scope is not None:
                self.db.execute('INSERT OR REPLACE INTO backup_verified(account,task_id,root,folders,at,coverage) VALUES(?,?,?,?,?,?)',
                                (task.identity,job.task_id or 'primary',task.archive_root or 'default',
                                 json.dumps(task_folders(task)),self._now(),scope))
            if not fault and job.action in ('backup','sample') and status not in (*_BACKUP_OK,'empty','cancelled','needs_auth','pending_verification'):
                fault = 'unverified'
            if fault == 'incomplete' and job.engine_summary:
                if job.engine_summary.get('listing_complete') is False:
                    fault = 'listing_incomplete'
                elif (job.engine_summary.get('assets_failed') or 0) >= 10:
                    fault = 'many_incomplete'
            if fault or verified:
                # The opening event also captures the task bound by a scheduled claim.
                destination=None
                if job.action=='backup':
                    arch_root = getattr(task, 'archive_root', None)
                    dest_key = f'{arch_root}:{task.folder}' if arch_root else task.folder
                    destination=uuid.uuid5(uuid.UUID(task.identity), dest_key).hex
                root_id = getattr(task, 'archive_root', None) or 'default'
                self.db.execute("""
                    INSERT INTO volume_observation(reason,account_id,occurred,destination,run_id,root_id,coverage,task_id)
                    VALUES(?,?,?,?,?,?,?,(SELECT task_id FROM run_events WHERE run_id=? AND code='running'))
                """,(fault or 'verified',task.identity,self._now(),destination,job.id,root_id,scope,job.id))

    def download(self, task, job, session):
        with self.lock:
            row = self.db.execute('SELECT generation FROM sessions WHERE id=? AND needs_auth=0',
                                  (task.identity,)).fetchone()
        if not row:
            raise Stop('needs_auth')
        source = self.state/row[0]
        if source.is_symlink() or not source.is_dir() or any(
                f.is_symlink() or not f.is_file() for f in source.iterdir()):
            raise Stop('needs_auth')
        shutil.copytree(source, session)
        active_volume = resolve_volume(getattr(task, 'archive_root', None), self.volume, self.state)
        bound_identity = active_volume.check()
        job.coverage = coverage(task,bound_identity) if bound_identity is not None else None
        with self.lock:
            self.db.execute('UPDATE runs SET coverage=? WHERE id=?',(job.coverage,job.id))
        def check_root():
            if active_volume.check() != bound_identity:
                raise RootFault('mount')
        job.guard = check_root
        self.engine(task, 'verify', session, job, None)
        if job.action == 'list_names':
            candidate = active_volume.root if task.folder == '.' else active_volume.root / task.folder
            dest = candidate if (candidate.is_dir() and not candidate.is_symlink()) else active_volume.root
            self.engine(task, job.action, session, job, dest)
            job.check()
            return
        sample = job.action == 'sample'
        folders = ('trial-' + job.id,) if sample else task_folders(task)
        with ExitStack() as stack:
            # A former worker may have stopped between publication and temp cleanup.
            # The current root grant must still match before removing its pinned scratch file.
            pending_scratch = 0
            def recover_writer(folder, check):
                nonlocal pending_scratch
                with self.lock:
                    pending_scratch += scratch.recover(self.db, [(active_volume.root/folder).absolute()], check)
            job.scratch_db = str(self.state/'runtime.db')
            guards = [stack.enter_context(active_volume.target(f, task.identity, checkpoint=job.check,
                       before_inspect=lambda guard, folder=f: recover_writer(folder, guard)))
                      for f in folders]
            if pending_scratch:
                self.record_log(job, f'{pending_scratch} 个临时目录尚未核实，已保留记录，请检查目录内容和权限',
                                level='warn', category='delete')
            def guard_all():
                check_root()
                for g in guards:
                    g()
            job.guard = guard_all
            job.guard_publication = True
            job.check()
            dest = active_volume.root if folders[0] == '.' else active_volume.root / folders[0]
            if job.action in ('backup','xmp_only'):
                if job.action == 'backup':
                    with self.lock:
                        backup_conflicts.begin_scan(self.db,job.task_id or 'primary',task,job.id)
                job.inventory = dict(scratch_pending=bool(pending_scratch), db=str(self.state/'runtime.db'),run=job.id,volume=active_volume.check(),
                                     roots=[str((active_volume.root / f).absolute()) for f in folders])
                if job.action=='backup' and task.advanced and task.advanced.has_destructive():
                    job.inventory['cleanup']=task.advanced.model_dump(exclude_defaults=True)
                if job.action == 'xmp_only':
                    job.inventory['metadata_scope'] = [job.task_id or 'primary',task.identity,backup_conflicts.destination(task)]
            self.engine(task, job.action, session, job, dest)
            job.check()
            count = 0
            incomplete = False
            for g in guards:
                c, inc = g.inspect(job.check)
                count += c
                incomplete = incomplete or inc
            if incomplete:
                raise Stop('incomplete')
            if isinstance(job.engine_summary, dict):
                failed_assets = int(job.engine_summary.get('assets_failed', 0))
                listing_ok = job.engine_summary.get('listing_complete', True)
                cleanup = []
                if job.engine_summary.get('cleanup_notice'):
                    cleanup.append(f"清理未完成：{job.engine_summary['cleanup_notice']}")
                if held := int(job.engine_summary.get('cleanup_held', 0)):
                    cleanup.append(f'{held} 项清理待核对，本轮保留')
                if cleanup:
                    self.record_log(job, '；'.join(cleanup), level='warn', category='delete')
                issues = []
                if failed_assets > 0:
                    issues.append(f'{failed_assets} 项云端资产未备份完整')
                if listing_ok is False:
                    issues.append('云端清单未完整遍历')
                if issues:
                    self.record_log(job, '；'.join(issues), level='error', category='error')
                    raise Stop('incomplete')
                pending = int(job.engine_summary.get('assets_pending_import', 0))
                if not sample and pending:
                    self.record_log(job, f'云端清单已遍历；{pending} 项已有资产待核验，未登记为已备份', level='info')
                    raise Stop('pending_verification')
                if job.action == 'backup' and cleanup:
                    raise Stop('cleanup_pending')
            if sample:
                job.files=count
                if not count:
                    raise Stop('empty')

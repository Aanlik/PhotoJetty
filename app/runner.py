"""M1 single active operation. Only the current challenge lives in memory."""
from contextlib import ExitStack
import os
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import uuid
from pathlib import Path

from .config import task_folders
from .authorized_mounts import resolve_volume
from .volume import RootFault, TargetFault
from .events import EventLog, TERMINAL
from .retention import load_retention
from .run_logs import RunLogStore
from .scheduler import check_destination, init_schedule, record_auth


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
    def __init__(self, action, account, task_id=None, region=None):
        self.task_id,self.region = task_id,region
        self.account = account
        self.id = secrets.token_hex(12)
        self.action = action
        self.stage = 'running'
        self.started = int(time.time())
        self.cv = threading.Condition()
        self.cancelled = False
        self.secret = None
        self.guard = lambda: None
        self.files = None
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
            CREATE TABLE IF NOT EXISTS sessions(
                id TEXT PRIMARY KEY, generation TEXT, refreshed INTEGER, needs_auth INTEGER);
        """)
        columns={row[1] for row in self.db.execute('PRAGMA table_info(volume_observation)')}
        if 'task_id' not in columns:
            self.db.execute('ALTER TABLE volume_observation ADD COLUMN task_id TEXT')
        if 'occurred' not in columns:
            self.db.execute('ALTER TABLE volume_observation ADD COLUMN occurred INTEGER')
        if 'destination' not in columns:
            self.db.execute('ALTER TABLE volume_observation ADD COLUMN destination TEXT')
        if 'run_id' not in columns:
            self.db.execute('ALTER TABLE volume_observation ADD COLUMN run_id TEXT')
        init_schedule(self.db)
        # Upgrade sessions invalidated before the scheduler was connected.
        self.db.execute('INSERT OR IGNORE INTO schedule_pause SELECT id,? FROM sessions WHERE needs_auth=1',
                        (self._now(),))
        self.log = EventLog(self.db)
        self.logs_db = sqlite3.connect(state/'run_logs.db', check_same_thread=False, isolation_level=None)
        self.logs_db.row_factory = sqlite3.Row
        self.run_logs = RunLogStore(self.logs_db)
        self.db.execute("UPDATE runs SET stage='interrupted' WHERE stage='running'")

    def close(self):
        with self.lock:
            self.logs_db.close()
            self.db.close()

    def record_log(self, job, message, *, level=None, category=None):
        with self.lock:
            try:
                self.run_logs.append(job.id, message, level=level, category=category, email=job.account)
            except sqlite3.Error:
                pass

    def record_op_log(self, op_run_id, message, *, level=None, category=None, email=None):
        with self.lock:
            try:
                self.run_logs.append(op_run_id, message, level=level, category=category, email=email)
            except sqlite3.Error:
                pass

    def get_run_logs(self, run_id, *, category=None, after=0, limit=200):
        with self.lock:
            return self.run_logs.read(run_id, category=category, after=after, limit=limit)

    def clear_run_logs(self, run_id=None):
        with self.lock:
            if self.current and (run_id is None or self.current.id == run_id):
                raise BlockingIOError
            if run_id is not None:
                logs_deleted = self.run_logs.delete_run(run_id)
                events_deleted = self.log.clear(run_id)
            else:
                logs_deleted = self.run_logs.clear()
                events_deleted = self.log.clear()
            return {'cleared': logs_deleted, 'events_cleared': events_deleted}

    def clear_events(self):
        with self.lock:
            if self.current:
                raise BlockingIOError
            events_deleted = self.log.clear()
            logs_deleted = self.run_logs.clear()
            return {'cleared': events_deleted, 'logs_cleared': logs_deleted}

    def prune_logs(self, *, max_age_days=None):
        with self.lock:
            days = load_retention(self.state)['log_retention_days'] if max_age_days is None else max_age_days
            active_id = self.current.id if self.current else None
            try:
                logs_deleted = self.run_logs.prune_old(max_age_days=days, exclude_run_id=active_id)
                events_deleted = self.log.prune_old(max_age_days=days)
                return {'logs_deleted': logs_deleted, 'events_deleted': events_deleted}
            except sqlite3.Error:
                return {'logs_deleted': 0, 'events_deleted': 0}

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

    def export_events(self, **filters):
        with self.lock:
            return self.log.export_page(**filters)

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
            return [dict(r) for r in self.db.execute("""
                SELECT r.*, e.schedule_claim IS NOT NULL AS scheduled
                FROM run_events e JOIN runs r ON r.id=e.run_id
                WHERE e.task_id=? AND e.account_id=? AND e.code='running'
                ORDER BY e.seq DESC LIMIT 3
            """,(task_id,account_id))]

    def history(self):
        with self.lock:
            return [dict(r) for r in self.db.execute("""
                SELECT r.*, e.task_id, e.account_id, e.schedule_claim IS NOT NULL AS scheduled
                FROM runs r
                LEFT JOIN run_events e ON e.run_id=r.id AND e.code='running'
                ORDER BY r.rowid DESC LIMIT 50
            """)]

    def status(self):
        with self.lock:
            if self.current:
                return dict(id=self.current.id, action=self.current.action, stage=self.current.stage,
                            cancelling=self.current.cancelled, started=self.current.started,
                            task_id=self.current.task_id,
                            account=self.current.account, region=self.current.region)
            return next(iter(self.history()), {})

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
            check_destination(self.state,row['task_id'],task)
            return self._start(task,'backup',claim,task_id=row['task_id'])
        finally:
            self.lock.release()

    def _start(self, task, action, claim, task_id=None):
        if action not in ('auth', 'sample', 'backup', 'dry_run', 'xmp_only', 'list_names'):
            raise ValueError
        with self.lock:
            if self.write_blocked:
                raise OSError("run ledger unavailable")
            if self.current:
                raise BlockingIOError
            job = Job(action, task.email, task_id, task.region)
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
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            now = self._now()
            self.db.execute('INSERT OR REPLACE INTO sessions VALUES(?,?,?,0)',
                            (account, generation, now))
            record_auth(self.db, account, now, verified=True)
            self.db.execute("UPDATE runs SET stage='completed' WHERE id=?",(generation,))

    def check_storage(self):
        with self.lock:
            try:
                self.volume.check()
            except OSError:
                return False
            self.db.execute("INSERT INTO volume_observation(reason) VALUES('verified')")
            return True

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
        except Exception:
            status = 'failed'
        finally:
            with self.lock:
                # Serialize accepted cancellation with the final recovery decision.
                # Auth commits its session separately while holding this same lock.
                if job.cancelled and fault=='stream_exhausted':
                    status,fault='cancelled',None
                if job.cancelled and job.action!='auth' and status in ('completed','empty'):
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
                self.record_log(job, detail, level='info' if status in ('completed', 'empty') else 'error',
                                category='error' if status not in ('completed', 'empty', 'cancelled') else 'system')
                try:
                    days = load_retention(self.state)['log_retention_days']
                    self.run_logs.prune_old(max_age_days=days)
                    self.log.prune_old(max_age_days=days)
                except sqlite3.Error:
                    pass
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
            self.db.execute('UPDATE runs SET stage=?,files=? WHERE id=?',
                            (status, job.files, job.id))
            verified=(job.action=='backup' and status=='completed') or (
                job.action=='sample' and status in ('completed','empty'))
            if fault or verified:
                # The opening event also captures the task bound by a scheduled claim.
                destination=None
                if job.action=='backup':
                    arch_root = getattr(task, 'archive_root', None)
                    dest_key = f'{arch_root}:{task.folder}' if arch_root else task.folder
                    destination=uuid.uuid5(uuid.UUID(task.identity), dest_key).hex
                self.db.execute("""
                    INSERT INTO volume_observation(reason,account_id,occurred,destination,run_id,task_id)
                    VALUES(?,?,?,?,?,(SELECT task_id FROM run_events WHERE run_id=? AND code='running'))
                """,(fault or 'verified',task.identity,self._now(),destination,job.id,job.id))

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
        active_volume.check()
        self.engine(task, 'verify', session, job, None)
        if job.action in ('dry_run', 'list_names'):
            candidate = active_volume.root/task.folder
            dest = candidate if (candidate.is_dir() and not candidate.is_symlink()) else active_volume.root
            self.engine(task, job.action, session, job, dest)
            job.check()
            return
        sample = job.action == 'sample'
        folders = ('trial-' + job.id,) if sample else task_folders(task)
        with ExitStack() as stack:
            guards = [stack.enter_context(active_volume.target(f, task.identity, checkpoint=job.check))
                      for f in folders]
            def guard_all():
                for g in guards:
                    g()
            job.guard = guard_all
            job.check()
            dest = active_volume.root/folders[0]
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
            if sample:
                job.files=count
                if not count:
                    raise Stop('empty')

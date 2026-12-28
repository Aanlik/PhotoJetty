"""Opt-in, caller-driven scheduling. No timer, network or background worker.

Use Config(path, ScheduledTask) for the existing task TOML. A serial owner calls
sync on enable/config changes, tick on wake and finish only after Runner exits.
Other owners may contend for the same SQLite gate. Unknown hand-offs stay held.
"""
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import re
import secrets
import sqlite3
from typing import Annotated, Literal, Protocol
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, field_validator

from .config import Config, Task, folders_overlap, task_files, task_folders
from .events import PHASES, TERMINAL


class Rule(BaseModel):
    model_config = ConfigDict(extra='forbid',strict=True,frozen=True)


class Manual(Rule):
    mode: Literal['manual'] = 'manual'


class Interval(Rule):
    mode: Literal['interval']
    hours: int = Field(gt=0)

    def after(self, now):
        return now + self.hours * 3600


class Fixed(Rule):
    """One daily wall time. Skip nonexistent slots; use only the first fold."""
    mode: Literal['fixed']
    cron: str
    timezone: str

    @field_validator('cron')
    @classmethod
    def daily(cls, value):
        if not re.fullmatch(r'(?:[0-5]?[0-9]) (?:[01]?[0-9]|2[0-3]) \* \* \*', value):
            raise ValueError('expected daily minute and hour')
        return value

    @field_validator('timezone')
    @classmethod
    def zone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError,ValueError,OSError):
            raise ValueError('unknown time zone') from None
        return value

    def after(self, now):
        zone = ZoneInfo(self.timezone)
        minute,hour = map(int,self.cron.split()[:2])
        day = datetime.fromtimestamp(now,UTC).astimezone(zone).date()
        while True:
            wall = datetime(day.year,day.month,day.day,hour,minute)
            slot = int(wall.replace(tzinfo=zone,fold=0).timestamp())
            if slot > now and datetime.fromtimestamp(slot,zone).replace(tzinfo=None)==wall:
                return slot
            day += timedelta(days=1)


class ScheduledTask(Task):
    schedule: Annotated[Manual | Interval | Fixed,Field(discriminator='mode')] = Manual()


def check_destination(root, task_id, task):
    """Refuse before accepting a claim if a peer may own any destination."""
    task_root = getattr(task, 'archive_root', None)
    folders = task_folders(task)
    try:
        peers=dict(task_files(root))
        primary=root/'config.toml'
        if primary.exists() or primary.is_symlink():
            peers['primary']=primary
        for key,path in peers.items():
            if key==task_id:
                continue
            if path.is_symlink() or not path.is_file():
                raise BlockingIOError
            peer=Config(path,ScheduledTask).read().task
            if not peer:
                raise BlockingIOError
            if folders_overlap(task_root, folders, getattr(peer, 'archive_root', None), task_folders(peer)):
                raise BlockingIOError
    except OSError as exc:
        raise BlockingIOError('scheduled destination unavailable') from exc


class Dispatch(Protocol):
    def start(self, task: Task, action: str) -> str: ...


def init_schedule(db):
    db.executescript("""
            CREATE TABLE IF NOT EXISTS schedule_state(
                task_id TEXT PRIMARY KEY, account_id TEXT NOT NULL, version TEXT NOT NULL,
                due TEXT, claim TEXT UNIQUE, run_id TEXT UNIQUE, claimed_at INTEGER, resumed_at INTEGER);
            CREATE TABLE IF NOT EXISTS schedule_prior_resume(
                seq INTEGER PRIMARY KEY, task_id TEXT NOT NULL, at INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS schedule_pause(
                account_id TEXT PRIMARY KEY, since INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS schedule_manual_pause(
                task_id TEXT PRIMARY KEY, since INTEGER NOT NULL);
        """)


def is_manually_paused(db, task_id: str) -> int | None:
    row = db.execute('SELECT since FROM schedule_manual_pause WHERE task_id=?', (task_id,)).fetchone()
    return int(row[0]) if row else None


def set_manual_pause(db, task_id: str, now: int, *, paused: bool) -> bool:
    """Caller holds a write transaction; resuming skips overdue slots."""
    if paused:
        db.execute('INSERT OR IGNORE INTO schedule_manual_pause VALUES(?,?)', (task_id, now))
        return True
    if db.execute('DELETE FROM schedule_manual_pause WHERE task_id=?', (task_id,)).rowcount:
        db.execute("""INSERT INTO schedule_prior_resume(task_id,at)
                      SELECT task_id,resumed_at FROM schedule_state
                      WHERE task_id=? AND resumed_at IS NOT NULL""", (task_id,))
        db.execute('UPDATE schedule_state SET resumed_at=? WHERE task_id=?', (now, task_id))
    return False


def record_auth(db, account, now, *, verified):
    """Caller holds a write transaction; never dispatch or acquire another lock."""
    if not verified:
        db.execute('INSERT OR IGNORE INTO schedule_pause VALUES(?,?)',(account,now))
    elif db.execute('DELETE FROM schedule_pause WHERE account_id=?',(account,)).rowcount:
        # Preserve earlier unconsumed recoveries: the first may have already
        # moved an overdue interval beyond the second recovery.
        db.execute("""INSERT INTO schedule_prior_resume(task_id,at)
                      SELECT task_id,resumed_at FROM schedule_state
                      WHERE account_id=? AND resumed_at IS NOT NULL""",(account,))
        db.execute('UPDATE schedule_state SET resumed_at=? WHERE account_id=?',(now,account))


class Scheduler:
    def __init__(self, config: Config, path, clock, runner: Dispatch, *,
                 dispatch_enabled=False, task_id='primary'):
        if config.schema is not ScheduledTask:
            raise ValueError('schedule-aware task config required')
        self.config, self.clock, self.runner = config,clock,runner
        self.enabled = dispatch_enabled is True
        self._durable = callable(getattr(runner,'start_scheduled',None))
        self.task_id = task_id
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        init_schedule(self.db)

    def close(self):
        self.db.close()

    @contextmanager
    def _transaction(self):
        with self.config.lock, self.db:
            self.db.execute('BEGIN IMMEDIATE')
            yield

    def _row(self):
        return self.db.execute('SELECT * FROM schedule_state WHERE task_id=?',
                               (self.task_id,)).fetchone()

    def _sync(self, snap, now):
        state = self._row()
        if state and state['claim']:
            return None
        if snap.repair:
            return None
        task = snap.task
        if not task or isinstance(task.schedule,Manual):
            self._discard_state()
            return None
        if not state or state['version'] != snap.version:
            due = task.schedule.after(now)
            # Decimal text avoids imposing the SQLite signed integer ceiling on N.
            self._discard_state()
            self.db.execute("""INSERT INTO schedule_state
                (task_id,account_id,version,due) VALUES(?,?,?,?)""",
                (self.task_id,task.identity,snap.version,str(due)))
            return due
        due = int(state['due'])
        resumed = state['resumed_at']
        if resumed is not None:
            due = self.recovered_due(self.db,state,task.schedule,due)
            self._clear_prior()
            self.db.execute('UPDATE schedule_state SET due=?,resumed_at=NULL WHERE task_id=?',
                            (str(due),self.task_id))
        return due

    def _clear_prior(self):
        self.db.execute('DELETE FROM schedule_prior_resume WHERE task_id=?',(self.task_id,))

    def _discard_state(self):
        self._clear_prior()
        self.db.execute('DELETE FROM schedule_state WHERE task_id=?',(self.task_id,))

    @staticmethod
    def recovered_due(db,state,rule,due,*,ended=None):
        latest=state['resumed_at']
        if latest is None:
            return due
        if isinstance(rule,Fixed):
            return rule.after(latest) if ended is None or latest>=ended else due
        for (at,) in db.execute('SELECT at FROM schedule_prior_resume WHERE task_id=? ORDER BY seq',
                                (state['task_id'],)):
            if due<=at:
                due=rule.after(at)
        return rule.after(latest) if due<=latest else due

    def pending(self):
        row = self._row()
        if row and row['claim']:
            return dict(claim=row['claim'],run_id=row['run_id'],claimed_at=row['claimed_at'])
        return None

    def sync(self):
        with self._transaction():
            return self._sync(self.config.read(),self.clock.now)

    def pause(self, account):
        with self._transaction():
            record_auth(self.db,account,self.clock.now,verified=False)

    def verified(self, account):
        with self._transaction():
            record_auth(self.db,account,self.clock.now,verified=True)

    def tick(self, *, expected_version=None):
        if not self.enabled:
            return None
        with self._transaction():
            now = self.clock.now
            snap = self.config.read()
            if expected_version is not None and snap.version != expected_version:
                return None
            due = self._sync(snap,now)
            if snap.task and snap.task.advanced and snap.task.advanced.has_destructive():
                return None
            if due is None or due > now:
                return None
            if self.db.execute('SELECT 1 FROM schedule_pause WHERE account_id=?',
                               (snap.task.identity,)).fetchone():
                return None
            if self.db.execute('SELECT 1 FROM schedule_manual_pause WHERE task_id=?',
                               (self.task_id,)).fetchone():
                return None
            claim = ('reserved:' if self._durable else '') + secrets.token_hex(16)
            self.db.execute('UPDATE schedule_state SET claim=?,claimed_at=? WHERE task_id=?',
                            (claim,now,self.task_id))
        # Never hold a SQLite write transaction across Runner.start, which can
        # use the same runtime.db. Only explicit refusal proves no run started.
        with self.config.lock:
            current = self._row()
            if (not current or current['claim'] != claim or self.config.read().version != snap.version or
                    self.db.execute('SELECT 1 FROM schedule_pause WHERE account_id=?',
                                    (snap.task.identity,)).fetchone() or
                    self.db.execute('SELECT 1 FROM schedule_manual_pause WHERE task_id=?',
                                    (self.task_id,)).fetchone() or
                    current['resumed_at'] is not None):
                self._release(claim)
                return None
            try:
                if self._durable:
                    return self.runner.start_scheduled(snap.task,claim)
                check_destination(self.config.path.parent,self.task_id,snap.task)
                run = self.runner.start(snap.task,'backup')
            except BlockingIOError:
                self._release(claim)
                return None
            if not isinstance(run,str) or not run:
                raise RuntimeError('unresolved runner hand-off')
            with self.db:
                self.db.execute('UPDATE schedule_state SET run_id=? WHERE claim=?',(run,claim))
            return run

    def _release(self, claim):
        with self.db:
            self.db.execute('UPDATE schedule_state SET claim=NULL,claimed_at=NULL WHERE claim=? AND run_id IS NULL',
                            (claim,))

    @staticmethod
    def evidence(db, state, now):
        """Use the exact persisted Runner ID, never latest history or filenames."""
        if not state['run_id'] or type(state['claimed_at']) is not int:
            return 'unknown',None
        if db.execute("""SELECT count(*) FROM sqlite_master WHERE type='table'
                              AND name IN ('runs','run_events')""").fetchone()[0] != 2:
            return 'unknown',None
        run = db.execute("SELECT * FROM runs WHERE id=? AND action='backup'",
                              (state['run_id'],)).fetchone()
        if not run:
            return 'unknown',None
        columns={r[1] for r in db.execute('PRAGMA table_info(run_events)')}
        if not {'task_id','schedule_claim'} <= columns or type(run['started']) is not int:
            return 'unknown',None
        # Do not filter to the expected terminal: that would hide a conflicting
        # outcome. Three non-phase records already prove ambiguity.
        placeholders=','.join('?' for _ in PHASES)
        markers = db.execute(f"""
            SELECT code,at,account_id,action,schedule_claim,task_id FROM run_events
            WHERE run_id=? AND (code IS NULL OR code NOT IN ({placeholders}))
            ORDER BY seq LIMIT 3
        """,(state['run_id'],*PHASES)).fetchall()
        if (not markers or markers[0]['code'] != 'running'
                or type(markers[0]['at']) is not int
                or not state['claimed_at'] <= run['started'] <= now
                or markers[0]['at'] != run['started']
                or markers[0]['task_id'] != state['task_id']
                or markers[0]['schedule_claim'] != state['claim']
                or any(m['account_id'] != state['account_id'] or m['action'] != 'backup'
                       for m in markers)):
            return 'unknown',None
        stage = run['stage']
        if stage == 'running' and len(markers) == 1:
            return 'running',None
        if (stage not in TERMINAL or stage == 'unknown' or len(markers) != 2
                or markers[-1]['code'] != stage
                or markers[-1]['task_id'] not in (None,state['task_id'])
                or markers[-1]['schedule_claim'] is not None
                or type(markers[-1]['at']) is not int
                or not run['started'] <= markers[-1]['at'] <= now):
            return 'unknown',None
        return stage,markers[-1]['at']

    def reconcile(self, *, release_unstarted=True):
        """Only startup recovery may discard a reservation without an opening event."""
        with self._transaction():
            state = self._row()
            if not state or not state['claim']:
                return 'idle'
            if not state['claim'].startswith('reserved:') or not any(
                    r[1]=='schedule_claim' for r in self.db.execute('PRAGMA table_info(run_events)')):
                return 'unknown'
            if not state['run_id']:
                opening = self.db.execute('SELECT run_id FROM run_events WHERE schedule_claim=?',
                                          (state['claim'],)).fetchone()
                if opening is None:
                    if not release_unstarted:
                        return 'reserved'
                    # BEGIN IMMEDIATE serializes with EventLog.start. Removing
                    # the reservation fences any delayed launcher.
                    self.db.execute('UPDATE schedule_state SET claim=NULL,claimed_at=NULL WHERE task_id=?',
                                    (self.task_id,))
                    return 'not_started'
                candidate=dict(state,run_id=opening[0])
                stage,end=self.evidence(self.db,candidate,self.clock.now)
                if stage=='unknown' or self.db.execute(
                        'SELECT 1 FROM schedule_state WHERE run_id=?',(opening[0],)).fetchone():
                    return 'unknown'
                self.db.execute('UPDATE schedule_state SET run_id=? WHERE task_id=?',
                                (opening[0],self.task_id))
                state = candidate
            else:
                stage,end = self.evidence(self.db,state,self.clock.now)
            if end is not None:
                self._advance(state,end)
            return stage

    def finish(self, run_id, *, ended_at=None):
        with self._transaction():
            state = self._row()
            if not state or not run_id or state['run_id'] != run_id:
                return False
            if state['claim'].startswith('reserved:'):
                _,end = self.evidence(self.db,state,self.clock.now)
                if end is None:
                    return False
            else:
                # Legacy callback-only adapters supply their own end timestamp.
                end = self.clock.now if ended_at is None else ended_at
                if type(end) is not int or not state['claimed_at'] <= end <= self.clock.now:
                    raise ValueError('invalid completion time')
            self._advance(state,end)
            return True

    def _advance(self, state, end):
        now = self.clock.now
        snap = self.config.read()
        if snap.version == state['version']:
            due = snap.task.schedule.after(end)
            due = self.recovered_due(self.db,state,snap.task.schedule,due,ended=end)
            self._discard_state()
            self.db.execute('''INSERT INTO schedule_state(task_id,account_id,version,due)
                               VALUES(?,?,?,?)''',
                            (self.task_id,snap.task.identity,snap.version,str(due)))
        else:
            self._discard_state()
            self._sync(snap,now)

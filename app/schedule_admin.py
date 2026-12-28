"""Admin form adapter. Preview uses only reads; there is no dispatch entry point."""
from contextlib import closing
from datetime import datetime
import os
import re
import sqlite3
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from . import backup_conflicts
from .config import Conflict, Invalid, Task, quarantine_problem
from .destinations import Destinations
from .scheduler import (
    Fixed, Interval, Manual, ScheduledTask, Scheduler,
    is_manually_paused, set_manual_pause,
)


class ScheduleSyncFailed(Exception):
    """TOML is committed; retry only the runtime projection."""
    def __init__(self,task_id):
        self.task_id=task_id


def parse_form(data):
    if not isinstance(data,dict):
        raise Invalid
    if data=={'mode':'manual'}:
        return data
    if data.get('mode')=='interval' and set(data)=={'mode','hours'}:
        value=data['hours']
        if isinstance(value,str) and re.fullmatch('[1-9][0-9]*',value):
            return dict(mode='interval',hours=int(value))
    if data.get('mode')=='fixed' and set(data)=={'mode','time','timezone'}:
        value=data['time']
        if isinstance(value,str) and re.fullmatch('[0-9]{2}:[0-9]{2}',value):
            hour,minute=map(int,value.split(':'))
            return dict(mode='fixed',cron=f'{minute} {hour} * * *',timezone=data['timezone'])
    raise Invalid


def form(rule):
    if isinstance(rule,Fixed):
        minute,hour=map(int,rule.cron.split()[:2])
        return dict(mode='fixed',time=f'{hour:02d}:{minute:02d}',timezone=rule.timezone)
    if isinstance(rule,Interval):
        # Decimal strings avoid the JavaScript safe-integer ceiling.
        return dict(mode='interval',hours=str(rule.hours))
    return dict(mode='manual')


class ScheduleAdmin:
    def __init__(self, config, runner, clock, *, task_id="primary"):
        self.task_id=task_id
        self.config,self.runner,self.clock=config,runner,clock
        self.path=runner.state/'runtime.db'
        with closing(Scheduler(config,self.path,clock,runner,task_id=task_id)) as scheduler:
            scheduler.reconcile()
            try:
                scheduler.sync()
            except sqlite3.Error:
                # Only a readable, demonstrably stale projection can be retried
                # from the admin page. Never mask a ledger or claim failure.
                if not self._needs_sync(self.config.read(),self._state()):
                    raise

    @staticmethod
    def _needs_sync(snap,state):
        if not snap.task or (state and state['claim']):
            return False
        if isinstance(snap.task.schedule,Manual):
            return state is not None
        return state is None or state['version']!=snap.version

    def draft(self, data, snap):
        values=Task.parse(data['task']).model_dump()
        if (snap.task and 'bounded_retry' not in values and 'intent' not in data
                and snap.task.bounded_retry):
            values['bounded_retry']=True
        if (snap.task and 'advanced' not in data['task'] and 'intent' not in data
                and snap.task.advanced is not None and snap.task.advanced.has_overrides()):
            values['advanced']=snap.task.advanced.model_dump(exclude_defaults=True)
        if 'schedule' in data:
            values['schedule']=parse_form(data['schedule'])
        elif snap.task:
            # Existing task-only callers must not implicitly disable a plan.
            values['schedule']=snap.task.schedule.model_dump()
        task = ScheduledTask.parse(values)
        if problem := quarantine_problem(task):
            raise Invalid(problem)
        return task

    def directory_conflict(self, task, snap):
        if not snap.task or snap.task.identity == task.identity:
            return False
        return bool(Destinations(self.runner.state, self.runner.volume).overlap(task, snap.task))

    def save(self, data):
        with self.config.lock:
            snap=self.config.read()
            state=self._state()
            if snap.version!=data['version'] or (state and state['claim']):
                raise Conflict
            task=self.draft(data,snap)
            if 'intent' in data:
                expected = 'replace' if snap.task else 'create'
                if data['intent'] != expected or self.directory_conflict(task,snap):
                    raise Conflict
            # Revoke before replacing the TOML: a crash must not publish new
            # settings while leaving an older destructive grant armed.
            if snap.task and backup_conflicts.task_settings(snap.task) != backup_conflicts.task_settings(task):
                backup_conflicts.revoke_cleanup_approvals(self.runner.db, self.task_id)
            self.config.save(task.model_dump(),snap.version)
            try:
                self._sync()
            except (sqlite3.Error,OSError):
                raise ScheduleSyncFailed(self.task_id) from None

    def retry_sync(self,version):
        with self.config.lock:
            snap=self.config.read()
            state=self._state()
            if not snap.task or snap.version!=version or (state and state['claim']):
                raise Conflict
            self._sync()

    def set_paused(self, paused: bool) -> bool:
        with self.config.lock, self.runner.db:
            self.runner.db.execute('BEGIN IMMEDIATE')
            return set_manual_pause(self.runner.db, self.task_id, self.clock.now, paused=paused)

    def _sync(self):
        with closing(Scheduler(self.config,self.path,self.clock,self.runner,task_id=self.task_id)) as scheduler:
            scheduler.sync()

    def _state(self):
        return self.runner.db.execute("SELECT * FROM schedule_state WHERE task_id=?",(self.task_id,)).fetchone()

    def describe(self, task, snap, *, adding=False):
        if not task:
            return None
        db=self.runner.db
        account=task.identity
        paused=db.execute('SELECT 1 FROM schedule_pause WHERE account_id=?',(account,)).fetchone()
        session=db.execute('SELECT needs_auth FROM sessions WHERE id=?',(account,)).fetchone()
        auth='paused' if paused or session and session[0] else 'verified' if session else 'unverified'
        rule=task.schedule
        if isinstance(rule,Fixed):
            zone=rule.timezone
        else:
            adv=getattr(task,'advanced',None)
            candidates=(
                getattr(adv,'archive_timezone',None) if adv is not None else None,
                os.environ.get('TZ'),
                'Asia/Shanghai',
                'UTC',
            )
            zone='UTC'
            for candidate in candidates:
                if not candidate:
                    continue
                try:
                    ZoneInfo(candidate)
                    zone=candidate
                    break
                except (ZoneInfoNotFoundError,ValueError,OSError):
                    continue
        state=None if adding else self._state()
        pending=bool(state and state['claim'])
        pending_status=None
        if pending:
            pending_status='unknown'
            if state['claim'].startswith('reserved:'):
                stage,end=Scheduler.evidence(db,state,self.clock.now)
                if end is not None:
                    pending_status='reconciling'
                elif stage=='running' and self.runner.current and self.runner.current.id==state['run_id']:
                    pending_status='running'
                elif not state['run_id'] and not db.execute(
                        'SELECT 1 FROM run_events WHERE schedule_claim=?',(state['claim'],)).fetchone():
                    pending_status='reserved'
        current=not adding and snap.task==task
        sync_required=current and self._needs_sync(snap,state)
        due=None
        label=None
        if not isinstance(rule,Manual) and not pending and not sync_required:
            if state and snap.task==task and state['version']==snap.version:
                due=Scheduler.recovered_due(db,state,rule,int(state['due']))
            else:
                due=rule.after(self.clock.now)
            try:
                label=datetime.fromtimestamp(due,ZoneInfo(zone)).strftime('%Y-%m-%d %H:%M:%S')
            except (OverflowError,OSError,ValueError):
                label='超出日历显示范围'
        manual_since = None if adding else is_manually_paused(db, self.task_id)
        return dict(rule=form(rule),timezone=zone,auth=auth,pending=pending,pending_status=pending_status,
                    sync_required=sync_required,
                    manual_paused=manual_since is not None,
                    manual_paused_since=manual_since,
                    due=str(due) if due is not None else None,next=label,
                    overdue=due is not None and due<=self.clock.now,dispatch_enabled=False)

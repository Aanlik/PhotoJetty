"""Task TOMLs share a single Runner. Caller holds runner.lock for mutations."""
from contextlib import closing
import secrets
import re
import sqlite3
import json

from . import backup_conflicts
from .notices import reminder
from .config import Config, Conflict, task_files, quarantine_problem
from .authorized_mounts import resolve_volume
from .config import task_folders
from .destinations import Destinations
from .scheduler import ScheduledTask, Scheduler
from .schedule_admin import ScheduleAdmin, ScheduleSyncFailed


def task_alias(key):
    return '主任务' if key=='primary' else '任务 '+key[:8]


class Catalog:
    def __init__(self,root,runner,clock):
        self.root,self.runner,self.clock=root,runner,clock
        runner.db.execute('CREATE TABLE IF NOT EXISTS deleted_configs(name TEXT PRIMARY KEY)')
        for (name,) in runner.db.execute('SELECT name FROM deleted_configs').fetchall():
            if re.fullmatch(r'\.deleted-[0-9a-f]{32}', name):
                self._finish_delete(root / name)
        self.items={'primary':self._plan('primary',root/'config.toml')}
        for key,path in task_files(self.root):
            self.items[key]=self._plan(key,path)

    def _plan(self,key,path):
        return ScheduleAdmin(Config(path,ScheduledTask),self.runner,self.clock,task_id=key)

    def dispatch_once(self, *, dispatch_enabled=False):
        """Explicit single pass; oldest due first, registration order breaks ties."""
        if dispatch_enabled is not True:
            return None
        with self.runner.lock:
            if self.runner.current or self.runner.write_blocked:
                return None
            ready=[]
            for plan in self.items.values():
                with closing(Scheduler(plan.config,plan.path,self.clock,self.runner,
                                       task_id=plan.task_id)) as scheduler:
                    if scheduler.pending():
                        scheduler.reconcile(release_unstarted=False)
                    due=scheduler.sync()
                    if due is not None and due<=self.clock.now:
                        ready.append((due,plan))
            for _,plan in sorted(ready,key=lambda item:item[0]):
                snap=plan.config.read()
                if not snap.task or not self.runner.linked(snap.task):
                    continue
                with closing(Scheduler(plan.config,plan.path,self.clock,self.runner,
                                       task_id=plan.task_id,dispatch_enabled=True)) as scheduler:
                    run=scheduler.tick(expected_version=snap.version)
                    if run is not None:
                        return run
        return None

    def lookup(self,key):
        if key not in self.items:
            raise Conflict
        return self.items[key]

    def tasks(self,excluding=None):
        for _, task in self.named_tasks(excluding):
            yield task

    def named_tasks(self,excluding=None):
        for key,plan in self.items.items():
            if key==excluding:
                continue
            snap=plan.config.read()
            if snap.repair or (not snap.task and key!='primary'):
                raise Conflict
            if snap.task:
                yield key, snap.task

        # Reserve externally added folders without registering or scheduling
        # new tasks until startup.
        for key,path in task_files(self.root):
            if key not in self.items:
                if not path.is_file() or path.is_symlink():
                    raise Conflict
                snap=Config(path,ScheduledTask).read()
                if not snap.task:
                    raise Conflict
                yield key, snap.task

    def occupied(self,task,excluding=None):
        return bool(self.destination_conflict(task, excluding))

    def destination_conflict(self, task, excluding=None):
        destinations = Destinations(self.runner.state, self.runner.volume)
        for key, peer in self.named_tasks(excluding):
            paths = destinations.overlap(task, peer)
            if paths:
                own, other = paths
                return f'目录「{own}」与{peer.display_name or task_alias(key)}的「{other}」重叠，请更换目录。'
        return None

    def save(self,plan,data,*,add=False):
        snap=plan.config.read()
        if snap.repair or data['version']!=snap.version:
            raise Conflict
        task=plan.draft(dict(data,intent='add') if add else data,snap)
        message = self.destination_conflict(task,None if add else plan.task_id)
        if message:
            raise Conflict(message)
        if (add or not snap.task or task.archive_root != snap.task.archive_root
                or task_folders(task) != task_folders(snap.task)):
            try:
                resolve_volume(task.archive_root, self.runner.volume, self.runner.state).check()
            except OSError:
                raise Conflict('目标目录未获授权或存储检查未通过，请重新检查。') from None
        if not add:
            plan.save(data)
            return plan.task_id
        if not snap.task:
            raise Conflict
        key=secrets.token_hex(16)
        path=self.root/f'task-{key}.toml'
        if key in self.items or path.exists() or path.is_symlink():
            raise Conflict
        new=self._plan(key,path)
        try:
            new.save(dict(task=data['task'],schedule=data['schedule'],version='new'))
        except ScheduleSyncFailed:
            # The new file already owns its destination, even before restart.
            self.items[key]=new
            raise
        self.items[key]=new
        return key

    def _finish_delete(self, parked):
        # Only committed deletions are queued; uncommitted files may be needed for recovery.
        try:
            parked.unlink(missing_ok=True)
            with self.runner.db as db:
                db.execute('DELETE FROM deleted_configs WHERE name=?', (parked.name,))
        except (OSError, sqlite3.Error):
            return False
        return True

    def delete(self, plan, version, *, remove_account):
        """Remove a configured task, and unlink the account on its last task."""
        config = plan.config
        with config.lock:
            snap = config.read()
            if not snap.task or snap.version != version:
                raise Conflict('任务已变化，请刷新列表后重试。')
            account = snap.task.identity
            shared = any(peer.identity == account for peer in self.tasks(excluding=plan.task_id))
            if remove_account == shared:
                raise Conflict('此账号关联的任务已变化，请刷新列表后重试。')
            db = self.runner.db
            if db.execute('SELECT 1 FROM schedule_state WHERE task_id=? AND claim IS NOT NULL',
                          (plan.task_id,)).fetchone():
                raise Conflict('此任务有待核对的计划运行，请先处理运行记录。')
            generation = None
            # Park the config outside task_files() while updating its live state.
            parked = config.path.with_name('.deleted-' + secrets.token_hex(16))
            config.path.rename(parked)
            try:
                db.execute('BEGIN IMMEDIATE')
                with db:
                    db.execute('INSERT INTO deleted_configs VALUES(?)', (parked.name,))
                    for table in ('schedule_state', 'schedule_prior_resume', 'schedule_manual_pause'):
                        db.execute(f'DELETE FROM {table} WHERE task_id=?', (plan.task_id,))
                    backup_conflicts.revoke_cleanup_approvals(db, plan.task_id)
                    if remove_account:
                        row = db.execute('SELECT generation FROM sessions WHERE id=?',
                                         (account,)).fetchone()
                        generation = row[0] if row else None
                        db.execute('DELETE FROM sessions WHERE id=?', (account,))
                        db.execute('DELETE FROM discovery_cache WHERE account_id=?', (account,))
                        db.execute('DELETE FROM schedule_pause WHERE account_id=?', (account,))
            except Exception:
                parked.rename(config.path)
                raise
            if plan.task_id != 'primary':
                del self.items[plan.task_id]
            session_removed = not remove_account or self.runner._remove_session_dir(generation)
            return not self._finish_delete(parked) or not session_removed

    def account_targets(self,identity,generation,kind):
        targets=[]
        with self.runner.lock:
            # The runtime can publish a new session before the observer closes
            # the old notice. Never attach that notice to a different generation.
            row = self.runner.db.execute(
                'SELECT refreshed,needs_auth FROM sessions WHERE id=? AND generation=?',
                (identity,generation)).fetchone()
            phases = ('expired',) if kind == 'expired' else ('renew','late')
            if not row or reminder(self.clock.now,*row) not in phases:
                return []
            for key,plan in self.items.items():
                snap=plan.config.read()
                if snap.task and snap.task.identity==identity:
                    targets.append(dict(id=key,version=snap.version))
        return targets

    def describe(self,plan,*,history=()):
        snap=plan.config.read()
        row=self.runner.db.execute('SELECT refreshed,needs_auth FROM sessions WHERE id=?',
                                   (snap.task.identity,)).fetchone() if snap.task else None
        schedule=plan.describe(snap.task,snap)
        recent=self.runner.recent(plan.task_id,snap.task.identity) if snap.task else []
        if schedule and schedule['pending_status']=='unknown':
            # A runs.stage value alone cannot resolve a missing or conflicting receipt.
            pending=self.runner.db.execute("""
                SELECT COALESCE(e.run_id, CASE WHEN NOT EXISTS (
                    SELECT 1 FROM run_events WHERE run_id=s.run_id AND code='running'
                ) THEN s.run_id END) FROM schedule_state s
                LEFT JOIN run_events e ON e.schedule_claim=s.claim
                WHERE s.task_id=? AND s.claim IS NOT NULL
            """,(plan.task_id,)).fetchone()
            if pending:
                for run in (*recent,*history):
                    if run['action']=='backup' and run['id']==pending[0]:
                        run['needs_review']=True
        try:
            overlap = self.destination_conflict(snap.task, plan.task_id) if snap.task else None
        except Conflict:
            overlap = '其他任务配置不可读，无法核对目标目录。'
        verified = self.runner.db.execute(
            'SELECT at FROM backup_verified WHERE account=? AND task_id=? AND root=? AND folders=? AND coverage=?',
            (snap.task.identity,plan.task_id,snap.task.archive_root or 'default',
             json.dumps(task_folders(snap.task)),self.runner.current_coverage(snap.task))).fetchone() if snap.task else None
        return dict(lastVerified=verified[0] if verified else None,destinationConflict=overlap,
                    quarantineProblem=quarantine_problem(snap.task),
                    taskAlias=task_alias(plan.task_id),
                    taskName=(snap.task.display_name if snap.task and snap.task.display_name else task_alias(plan.task_id)),
                    accountAlias='账号 '+snap.task.identity[:8] if snap.task else None,
                    reminder=reminder(self.clock.now,*row) if row else None,
                    unsupportedRetry=snap.unsupported_retry,
                    repair=snap.repair or (not snap.task and plan.task_id!='primary'),
                    task=snap.task.model_dump(exclude={'schedule'}) if snap.task else None,
                    schedule=schedule,version=snap.version,
                    recent=recent,
                    linked=self.runner.linked(snap.task))

"""Task TOMLs share a single Runner. Caller holds runner.lock for mutations."""
from contextlib import closing
import secrets

from .notices import reminder
from .config import Config, Conflict, folder_key, task_files, task_folders
from .scheduler import ScheduledTask, Scheduler
from .schedule_admin import ScheduleAdmin, ScheduleSyncFailed


def task_alias(key):
    return '主任务' if key=='primary' else '任务 '+key[:8]


class Catalog:
    def __init__(self,root,runner,clock):
        self.root,self.runner,self.clock=root,runner,clock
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
        for key,plan in self.items.items():
            if key==excluding:
                continue
            snap=plan.config.read()
            if snap.repair or (not snap.task and key!='primary'):
                raise Conflict
            if snap.task:
                yield snap.task

        # Reserve externally added folders without registering or scheduling
        # new tasks until startup.
        for key,path in task_files(self.root):
            if key not in self.items:
                if not path.is_file() or path.is_symlink():
                    raise Conflict
                snap=Config(path,ScheduledTask).read()
                if not snap.task:
                    raise Conflict
                yield snap.task

    def occupied(self,task,excluding=None):
        root = getattr(task, 'archive_root', None) or 'default'
        targets={(root, folder_key(f)) for f in task_folders(task)}
        return any(
            targets & {((getattr(t, 'archive_root', None) or 'default'), folder_key(f)) for f in task_folders(t)}
            for t in self.tasks(excluding)
        )

    def save(self,plan,data,*,add=False):
        snap=plan.config.read()
        if snap.repair or data['version']!=snap.version:
            raise Conflict
        task=plan.draft(dict(data,intent='add') if add else data,snap)
        if self.occupied(task,None if add else plan.task_id):
            raise Conflict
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
        return dict(taskAlias=task_alias(plan.task_id),
                    taskName=(snap.task.display_name if snap.task and snap.task.display_name else task_alias(plan.task_id)),
                    accountAlias='账号 '+snap.task.identity[:8] if snap.task else None,
                    reminder=reminder(self.clock.now,*row) if row else None,
                    unsupportedRetry=snap.unsupported_retry,
                    repair=snap.repair or (not snap.task and plan.task_id!='primary'),
                    task=snap.task.model_dump(exclude={'schedule'}) if snap.task else None,
                    schedule=schedule,version=snap.version,
                    recent=recent,
                    linked=self.runner.linked(snap.task))

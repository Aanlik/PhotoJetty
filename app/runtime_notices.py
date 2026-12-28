"""One ASGI-loop owner; Runner threads only wake the observer."""
import asyncio
from collections import defaultdict
from contextlib import asynccontextmanager
import logging
import re

from .task_catalog import task_alias
from .notices import Audience, Session, STORAGE, TARGET

log=logging.getLogger(__name__)


def audiences(catalog):
    names=defaultdict(list)
    emails={}
    for key,plan in catalog.items.items():
        task=plan.config.read().task
        if task:
            names[task.identity].append(task_alias(key))
            emails.setdefault(task.identity, task.email)
    return {key:Audience(emails.get(key) or ('账号 '+key[:8]),tuple(tasks)) for key,tasks in names.items()}


class RuntimeNotices:
    def __init__(self,runner,catalog,notices,refresh):
        self.runner,self.catalog=runner,catalog
        self.notices,self.refresh=notices,refresh
        self.wake=asyncio.Event()

    def scan(self):
        with self.runner.lock:
            targets=audiences(self.catalog)
            holds = [(key,snap.task) for key,plan in self.catalog.items.items()
                     if (snap:=plan.config.read()).task]
            observations=self.runner.db.execute(
                'SELECT seq,reason,account_id,task_id,occurred,destination,run_id,root_id,coverage FROM volume_observation ORDER BY seq LIMIT 100').fetchall()
            sessions=[Session(row[0],row[1],row[2],bool(row[3])) for row in self.runner.db.execute(
                'SELECT id,generation,refreshed,needs_auth FROM sessions') if row[0] in targets]
        # Never hold the runner lock across credential lookup or delivery.
        if (sessions or observations) and self.refresh:
            self.refresh()
        for key,task in holds:
            self.notices.cleanup_hold(f'{task.identity}:{key}:backup',task.email,task_alias(key),
                                     False)
        for seq,reason,account,key,occurred,destination,run_id,root_id,coverage in observations:
            location='target:'+destination if destination else None
            archive_scope=f'archive:{root_id or "default"}'
            action='backup' if destination else 'sample'
            scope=f'{account}:{key}:{coverage or "unverified-scope"}:{action}'
            if reason=='verified':
                if key and coverage:
                    self.notices.retire_previous_scopes(account,key,action,scope)
                    self.notices.resolve_engine_faults(scope)
                for fault in STORAGE:
                    self.notices.recover(archive_scope,fault,verified=True)
                if location:
                    for fault in TARGET:
                        self.notices.recover(location,fault,verified=True)
            else:
                # Never infer a failed run from today's account membership.
                known=key=='primary' or re.fullmatch(r'[0-9a-f]{32}',key or '')
                label=task_alias(key) if known else '任务未记录'
                alias=targets[account].alias if account in targets else ('账号 '+account[:8] if re.fullmatch(r'[0-9a-f]{32}',account or '') else '账号未记录')
                if reason in ('incomplete','listing_incomplete','many_incomplete','cleanup_conflict','unverified','not_started'):
                    self.notices.incomplete(scope,alias,label,action,occurred,run_id=run_id,detail=reason)
                elif reason=='stream_exhausted':
                    self.notices.exhausted(scope,alias,label,action,occurred,run_id=run_id)
                elif reason=='deadline':
                    self.notices.deadline(scope,alias,label,action,occurred,run_id=run_id)
                else:
                    self.notices.storage(location if reason in TARGET else archive_scope,reason,Audience(alias,(label,)),
                                         aborted=True,occurred=occurred,run_id=run_id)
            with self.runner.lock:
                self.runner.db.execute('DELETE FROM volume_observation WHERE seq=?',(seq,))
        if len(observations)==100:
            self.wake.set()
        for session in sessions:
            self.notices.session(session,targets[session.account])

    def check(self):
        try:
            self.scan()
        except Exception:
            # No provider details or source paths in logs. A later scan retries
            # decisions, not unacknowledged submissions.
            log.warning('通知状态检查失败，将重新检查')

    async def watch(self):
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(),timeout=60)
            except TimeoutError:
                pass
            self.wake.clear()
            self.check()

    @asynccontextmanager
    async def running(self):
        loop=asyncio.get_running_loop()
        self.runner.on_terminal=lambda:loop.call_soon_threadsafe(self.wake.set)
        self.check()
        task=asyncio.create_task(self.watch())
        try:
            yield
        finally:
            self.runner.on_terminal=None
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            self.check()

"""Notification decisions and single-owner delivery records.

Caller supplies current session snapshots, UTC epoch seconds, opaque IDs and
display-safe aliases. Only one notifier owns a ledger at a time.
"""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
import logging
import re
import sqlite3

from .delivery import DeliveryLedger, SMTPDelivery

DAY = 86400
REMIND_AFTER = (30 - 7) * DAY
TARGET = {
    'target_guard': '任务目录安全校验未通过',
    'target_readonly': '任务目录不可写',
    'target_not_empty': '目标目录非空且缺少归属标记',
}
STORAGE = {'binding_ledger':'目录绑定账本损坏或缺失，请从状态备份恢复', 'full':'空间不足', 'mount':'挂载丢失或身份不符', 'readonly':'目录不可写'}


@dataclass(frozen=True)
class Audience:
    alias: str
    tasks: tuple[str, ...]


@dataclass(frozen=True)
class Session:
    account: str
    generation: str
    refreshed: int | None
    needs_auth: bool


def alert_action(kind, reason):
    # A root check cannot verify a task's destination.
    return 'storage' if kind == 'storage' and reason in STORAGE else 'events'


def reminder(now,refreshed,needs_auth):
    if needs_auth:
        return 'expired'
    if refreshed is None:
        return 'no_baseline'
    delay=now-refreshed-REMIND_AFTER
    return 'normal' if delay<0 else 'renew' if delay<DAY else 'late'


@dataclass(frozen=True)
class Message:
    kind: str
    subject: str
    body: str


class Notices:
    def __init__(self, path, clock, send, *, enabled=False, subscriptions=(), admin=None, ingress=None):
        self.clock, self.send = clock, send
        self.ingress = ingress
        self._serial = None
        self._pending = {}
        self.enabled = enabled
        self.subscriptions = frozenset(subscriptions) if enabled else frozenset()
        self.db = sqlite3.connect(path)
        self.db.executescript("""
            CREATE TABLE IF NOT EXISTS notice(
                id INTEGER PRIMARY KEY, kind TEXT NOT NULL, scope TEXT NOT NULL,
                detail TEXT NOT NULL, occurred INTEGER NOT NULL, closed INTEGER,
                delivery TEXT NOT NULL);
            CREATE UNIQUE INDEX IF NOT EXISTS notice_once
                ON notice(kind,scope,detail) WHERE closed IS NULL;
        """)
        if not any(row[1]=='first_task' for row in self.db.execute('PRAGMA table_info(notice)')):
            self.db.execute('ALTER TABLE notice ADD COLUMN first_task TEXT')
        if not any(row[1]=='first_run' for row in self.db.execute('PRAGMA table_info(notice)')):
            self.db.execute('ALTER TABLE notice ADD COLUMN first_run TEXT')
        self.ledger = DeliveryLedger(self.db,clock,admin)

    def close(self):
        self.db.close()

    def test_delivery(self, request_id):
        row = self.db.execute("""
            SELECT delivery FROM notice WHERE kind='test' AND scope='smtp-test'
            AND detail=? AND closed IS NULL
        """, (request_id,)).fetchone()
        return row[0] if row else None

    def status(self, event):
        return self.db.execute('SELECT delivery FROM notice WHERE id=?',(event,)).fetchone()[0]

    def _close_previous(self, account, generation, expired):
        self.db.execute("""
            UPDATE notice SET closed=? WHERE scope=? AND closed IS NULL
            AND kind IN ('renew','expired') AND (detail != ? OR (kind='renew' AND ?))
        """,(self.clock.now,account,generation,expired))

    def _record(self, scope, detail, message, *, late_at=None, occurred=None, first_task=None, run_id=None):
        # Commit the claim before handing off: after a crash delivery is uncertain.
        kind = message.kind
        delivery = 'sending' if kind in self.subscriptions else 'local'
        with self.db:
            if kind in ('incomplete','deadline','stream_exhausted'):
                self.db.execute("UPDATE notice SET closed=? WHERE kind='recovered' AND scope=? AND closed IS NULL",(self.clock.now,scope))
            if kind in ('renew','expired'):
                self._close_previous(scope,detail,kind == 'expired')
            new = self.db.execute("""
                INSERT INTO notice(kind,scope,detail,occurred,delivery,first_task,first_run)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT DO NOTHING
            """, (kind,scope,detail,self.clock.now if occurred is None else occurred,delivery,first_task,run_id))
            if not new.rowcount:
                return self.db.execute("""
                    SELECT id FROM notice WHERE kind=? AND scope=? AND detail=? AND closed IS NULL
                """,(kind,scope,detail)).fetchone()[0]
            event = new.lastrowid
            if delivery == 'sending':
                # Only application-rendered display text, never transport data.
                self.db.execute('INSERT INTO notice_message VALUES(?,?,?,?)',
                                (event,message.subject,message.body,late_at))
                attempt = self.ledger.claim(event,'initial')
        if delivery == 'sending':
            self._deliver(event,attempt)
        return event

    @asynccontextmanager
    async def background_delivery(self):
        """Only transport leaves the loop. Drain claimed attempts before closing SQLite."""
        self._serial = asyncio.Lock()
        try:
            yield
        finally:
            if self._pending:
                await asyncio.gather(*self._pending.values(), return_exceptions=True)
            self._serial = None

    @staticmethod
    def _outcome(send, message):
        try:
            outcome = send(message)
        except Exception:
            return 'unknown'
        if type(outcome) is not str or outcome not in ('failed','sent','unknown'):
            return 'unknown'
        return outcome

    def _current_message(self, event):
        # The event id distinguishes a recurrence from a closed incident
        # at the same location. Only decide immediately before transport.
        row = self.db.execute("""
            SELECT n.kind,m.subject,m.body,m.late_at,n.detail FROM notice n
            JOIN notice_message m ON n.id=m.event
            WHERE n.id=? AND n.closed IS NULL
        """,(event,)).fetchone()
        if not row:
            return None
        kind, subject, body, late_at, detail = row
        if kind == 'renew' and late_at is not None and self.clock.now >= late_at:
            subject = subject.rsplit(' · ',1)[0] + ' · 建议重新认证'
        account = kind in ('renew','expired')
        if account or kind in ('storage','deadline','stream_exhausted','incomplete'):
            label = '检查存储' if alert_action(kind,detail)=='storage' else '查看运行记录'
            if self.ingress and self.ingress.origin:
                base = self.ingress.origin + getattr(self.ingress,'prefix','')
                page = 'account' if account else 'alert'
                body += f"\n{'打开账号页面' if account else label}：\n{base}/#/{page}/notice/{event}"
            else:
                body += f'\n在 PhotoJetty 中打开：设置 → 通知 · 发送记录 → #{event}'
                if not account:
                    body += f' → {label}'
        return Message(kind,subject,body)

    def _deliver(self, event, attempt):
        if self._serial is None:
            message = self._current_message(event)
            outcome = 'skipped' if message is None else self._outcome(self.send,message)
            return self.ledger.complete(event,attempt,outcome)
        # Capture the adapter selected at claim time, not a subsequent recipient.
        task = asyncio.create_task(self._dispatch(event,attempt,self.send))
        self._pending[event] = task
        return 'sending'

    async def _dispatch(self, event, attempt, send):
        try:
            async with self._serial:
                message = self._current_message(event)
                if message is None:
                    return self.ledger.complete(event,attempt,'skipped')
                if isinstance(send, SMTPDelivery):
                    outcome = await send.send_current(lambda: self._current_message(event))
                else:
                    outcome = await asyncio.to_thread(self._outcome,send,message)
                return self.ledger.complete(event,attempt,outcome)
        except (sqlite3.Error, RuntimeError):
            # Keep the durable claim for recovery; never acknowledge a result
            # not committed to the ledger or repeat the outbound submission.
            logging.getLogger(__name__).warning('投递记录未完成，请检查状态卷，重启后核对发送记录')
            return None
        finally:
            self._pending.pop(event,None)

    async def receipt(self, event):
        task = self._pending.get(event)
        if task is not None:
            # A disconnected HTTP client cannot cancel an accepted delivery.
            outcome = await asyncio.shield(task)
        else:
            outcome = self.status(event)
        if outcome is None or outcome == 'sending':
            raise sqlite3.OperationalError('delivery_not_committed')
        return outcome

    def audit(self, event):
        return self.ledger.audit(event)

    def records(self, *, event=None, before=None, account_target=None):
        # Never serialize messages, provider replies, scope IDs or session material.
        sql = """SELECT id,kind,occurred,delivery,closed,scope,
                        detail,first_task,first_run FROM notice"""
        args = []
        if event is not None:
            sql += " WHERE id=?"
            args.append(event)
        elif before is not None:
            sql += " WHERE id<?"
            args.append(before)
        rows = []
        for key,kind,at,outcome,closed,scope,detail,first_task,first_run in self.db.execute(sql+" ORDER BY id DESC LIMIT 31",args):
            eligible = (outcome == 'unknown' and closed is None and
                        bool(self.ledger.eligible(key,'unknown',self.subscriptions)))
            record = dict(id=key,kind=kind,occurred=at,delivery=outcome,
                          resolved=closed is not None,can_resend=eligible)
            if event is not None:
                record['attempts'] = self.audit(key)
                if kind in ('storage','deadline','stream_exhausted','incomplete'):
                    record['action'] = alert_action(kind,detail)
                    if isinstance(first_run,str) and re.fullmatch('[a-f0-9]{24}',first_run):
                        record['runId'] = first_run
                    if first_task and re.fullmatch(r'主任务|任务 [0-9a-f]{8}',first_task):
                        record['firstTask']=first_task
                    if kind in ('deadline','stream_exhausted','incomplete'):
                        record.update(source='正式备份' if scope.endswith(':backup') else '小批试备份',
                                      reason='引擎超过时限，已中止' if kind=='deadline' else {'not_started':'任务未启动，无法核实归档目录','unverified':'任务中断或失败，结果未核实','listing_incomplete':'云端清单不完整','many_incomplete':'至少十项资产未完成','cleanup_conflict':'有清理项已跳过，其他文件继续备份'}.get(detail,'有文件未核实，请查看运行记录') if kind=='incomplete' else '流传输重试耗尽，任务已中止')
                    else:
                        record.update(source='任务目录' if detail in TARGET else '归档存储',
                                      reason=TARGET.get(detail) or STORAGE.get(detail,'存储检查未通过'))
                elif kind=='cleanup_hold':
                    record.update(source='正式备份', reason='升级前的任务暂停记录；当前按任务设置逐项核对清理')
                    record['firstTask']=first_task
                elif kind in ('renew','expired') and re.fullmatch(r'[0-9a-f]{32}',scope):
                    record['source']='账号 '+scope[:8]
                    if account_target and closed is None:
                        targets=account_target(scope,detail,kind)
                        record['targets']=targets
                        record['target']=targets[0] if targets else None
            rows.append(record)
        return rows

    def review(self, event, token):
        return self.ledger.review(event,token,self.subscriptions)

    def resend(self, event, token, nonce, *, confirmed):
        self.ledger.confirm(event,token,nonce,confirmed)
        result = self._repeat(event,'manual')
        if result is None:
            raise PermissionError
        return result

    def retry_failed(self, event):
        return self._repeat(event,'retry')

    def _repeat(self, event, mode):
        expected = 'unknown' if mode == 'manual' else 'failed'
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            if not self.ledger.eligible(event,expected,self.subscriptions):
                return None
            attempt = self.ledger.claim(event,mode)
            self.db.execute("UPDATE notice SET delivery='sending' WHERE id=?",(event,))
        return self._deliver(event,attempt)

    def session(self, session, audience):
        # Only successful replacement changes generation, so it also separates
        # confirmed expiry cycles. A transport error is not a needs_auth signal.
        # A previously superseded generation must not close a newer incident.
        prior = self.db.execute("""
            SELECT kind,closed FROM notice WHERE scope=? AND detail=?
            AND kind IN ('renew','expired')
        """,(session.account,session.generation)).fetchall()
        if any(kind == 'expired' and (closed is not None or not session.needs_auth)
               for kind,closed in prior):
            return None
        if prior and all(closed is not None for _,closed in prior):
            return None
        phase=reminder(self.clock.now,session.refreshed,session.needs_auth)
        if phase=="expired":
            kind, title, action = 'expired', '需要重新验证', '重新验证'
        else:
            if phase in ('normal','no_baseline'):
                with self.db:
                    self._close_previous(session.account,session.generation,False)
                return None
            kind, action = 'renew', '重新认证'
            title = '建议重新认证' if phase == 'late' else '会话预计约一周后到期（估算），建议重新认证'
        tasks = '、'.join(audience.tasks) or '暂无关联任务'
        message = Message(kind, f'{audience.alias} · {title}',
                          f'受影响任务：{tasks}。请前往 Apple 账号 → {audience.alias} → {action}。')
        late_at = session.refreshed + REMIND_AFTER + DAY if kind == 'renew' else None
        return self._record(session.account, session.generation, message, late_at=late_at)

    def deadline(self,scope,alias,label,action,occurred,*,run_id=None):
        name='正式备份' if action=='backup' else '小批试备份'
        stamp=datetime.fromtimestamp(occurred,UTC).isoformat()
        message=Message('deadline',f'{alias} · {name}超时',
                        f'{stamp}，{alias} · {label} · {name}超过引擎时限，已中止。请查看运行记录。')
        return self._record(scope,'timeout',message,occurred=occurred,first_task=label,run_id=run_id)

    def cleanup_hold(self,scope,alias,label,blocked):
        if blocked:
            return self._record(scope,'legacy_cleanup',Message('cleanup_hold',f'{alias} · 正式备份已暂停',
                f'{label} 包含旧版删除或隔离规则，正式备份未获准运行。请核对备份范围，在高级设置中选择「改为仅下载」并保存；也可以保持暂停。'),first_task=label)
        with self.db:
            self.db.execute("UPDATE notice SET closed=? WHERE kind='cleanup_hold' AND scope=? AND closed IS NULL",
                            (self.clock.now,scope))

    def incomplete(self,scope,alias,label,action,occurred,*,run_id=None,detail="incomplete"):
        reason = {"not_started":"任务没有启动：归档目录重叠或其他任务目录不能核实","unverified":"任务中断或失败，无法确认结果","listing_incomplete":"云端清单不完整","many_incomplete":"至少十项资产未完成","cleanup_conflict":"有清理项已跳过，其他文件继续备份"}.get(detail,"有文件未能验证或下载未完成")
        message=Message('incomplete', f'{alias} · 备份未完整完成',
                        f'{label}：{reason}。请到侧边栏「冲突处理」查看对应任务；未处理的文件继续保留。')
        return self._record(scope,detail,message,occurred=occurred,first_task=label,run_id=run_id)

    def exhausted(self,scope,alias,label,action,occurred,*,run_id=None):
        name='正式备份' if action=='backup' else '小批试备份'
        stamp=datetime.fromtimestamp(occurred,UTC).isoformat()
        message=Message('stream_exhausted',f'{alias} · {name}重试耗尽',
                        f'{stamp}，{alias} · {label} · {name}流传输重试耗尽，任务已中止。'
                        '请查看运行记录，检查网络连接后重新运行任务。')
        return self._record(scope,'stream',message,occurred=occurred,first_task=label,run_id=run_id)

    def retire_previous_scopes(self,account,task,action,current):
        # Old-scope incidents are history, not evidence of a recovered backup.
        prefix = f'{account}:{task}:'
        with self.db:
            self.db.execute("""UPDATE notice SET closed=? WHERE closed IS NULL
                AND kind IN ('incomplete','deadline','stream_exhausted') AND scope!=?
                AND substr(scope,1,?)=? AND (scope=? OR scope LIKE ?)""",
                (self.clock.now,current,len(prefix),prefix,prefix+action,'%:'+action))

    def resolve_engine_faults(self,scope):
        with self.db:
            closed = self.db.execute("""UPDATE notice SET closed=? WHERE kind IN ('deadline','stream_exhausted','incomplete')
                            AND scope=? AND closed IS NULL""",(self.clock.now,scope))

        if closed.rowcount:
            self._record(scope,str(self.clock.now),Message('recovered','备份已恢复','下次运行已经完成，可在任务页查看最近完整备份时间。'))

    def storage(self, location, reason, audience, *, aborted, occurred=None, run_id=None):
        if reason in TARGET:
            cause=TARGET[reason]
            action='请查看运行记录，核对任务目录归属和权限，修复后重新运行该任务。'
        elif reason in STORAGE:
            cause=STORAGE[reason]
            action='请检查存储，修复后在「设置 → 存储检查」点击「重新检查」。'
        else:
            raise ValueError('unsupported storage incident')
        stamp = datetime.fromtimestamp(self.clock.now if occurred is None else occurred,UTC).isoformat()
        state = '已中止' if aborted else '未中止'
        tasks = '、'.join(audience.tasks)
        message = Message('storage', f'{audience.alias} · 严重存储异常',
                          f'{stamp}，{audience.alias} · {tasks} · {state}。'
                          f'原因：{cause}。{action}')
        first_task=tasks if re.fullmatch(r'主任务|任务 [0-9a-f]{8}',tasks) else None
        return self._record(location, reason, message, occurred=occurred, first_task=first_task,run_id=run_id)

    def recover(self, location, reason, *, verified):
        """Only pass True following a successful check of this exact condition."""
        if verified is not True:
            return False
        with self.db:
            return self.db.execute("""
                UPDATE notice SET closed=? WHERE kind='storage' AND scope=?
                AND detail=? AND closed IS NULL
            """,(self.clock.now,location,reason)).rowcount == 1

    def _delete_ids(self, ids: list[int]) -> int:
        if not ids:
            return 0
        deleted = 0
        for start in range(0, len(ids), 500):
            batch = ids[start:start + 500]
            marks = ','.join('?' for _ in batch)
            self.db.execute(f'DELETE FROM delivery_attempt WHERE event IN ({marks})', batch)
            self.db.execute(f'DELETE FROM notice_message WHERE event IN ({marks})', batch)
            cur = self.db.execute(f'DELETE FROM notice WHERE id IN ({marks})', batch)
            deleted += int(cur.rowcount or 0)
            if getattr(self, 'ledger', None) is not None:
                for nid in batch:
                    self.ledger.pending.pop(nid, None)
        return deleted

    def clear(self) -> int:
        """Delete all closed, settled notices and test emails (never touching sending or open alert records)."""
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            ids = [r[0] for r in self.db.execute(
                "SELECT id FROM notice WHERE delivery!='sending' AND (closed IS NOT NULL OR kind='test')"
            ).fetchall()]
            return self._delete_ids(ids)

    def prune_old(self, max_age_days: int = 30) -> int:
        """Delete closed, settled notices and test emails older than max_age_days."""
        cutoff = self.clock.now - int(max_age_days) * DAY
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            ids = [r[0] for r in self.db.execute(
                "SELECT id FROM notice WHERE delivery!='sending' AND (closed IS NOT NULL OR kind='test') AND occurred < ?",
                (cutoff,),
            ).fetchall()]
            return self._delete_ids(ids)

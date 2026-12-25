"""Local delivery boundary. No network implementation or credential handling."""
import asyncio
from dataclasses import dataclass
import secrets
import smtplib
import socket
import ssl


def _classify_smtp_error(exc: Exception) -> str:
    if isinstance(exc, smtplib.SMTPAuthenticationError):
        return '认证失败：请检查邮箱账号与授权码（注意不是登录密码）'
    if isinstance(exc, ssl.SSLError):
        return 'SSL/TLS 握手失败：请核对端口（465 为 SSL，587 为 STARTTLS）'
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return '连接 SMTP 服务器超时：请检查服务器地址、端口及外网连通性'
    if isinstance(exc, ValueError) and str(exc) == 'envelope_rejected':
        return '发件人或收件人被服务器拒绝：QQ/163/iCloud 要求发件人与登录邮箱一致'
    if isinstance(exc, (smtplib.SMTPConnectError, OSError)):
        return '无法连接到 SMTP 服务器：请检查主机名与端口'
    return 'SMTP 连接或提交失败，请核对服务器、端口和授权码'


class SMTPDelivery:
    """prepare() must not submit a message. submit() returns the final DATA code.

    One atomic envelope only. Partial acceptance or an absent final reply must
    not be treated as a definite failure. A positive reply means relay acceptance,
    not delivery to a mailbox.
    """
    def __init__(self, prepare, *, still_enabled=None):
        self.prepare = prepare
        self.still_enabled = still_enabled
        self.last_error: str | None = None

    def __call__(self, message):
        self.last_error = None
        try:
            relay = self.prepare()
        except Exception as exc:
            self.last_error = _classify_smtp_error(exc)
            return 'failed'
        try:
            return self._submit(relay,message)
        finally:
            self._close(relay)

    async def send_current(self, current):
        """Recheck on the ledger's own thread after SMTP envelope negotiation."""
        self.last_error = None
        try:
            relay = await asyncio.to_thread(self.prepare)
        except Exception as exc:
            self.last_error = _classify_smtp_error(exc)
            return 'failed'
        try:
            message = current()
            if message is None:
                return 'skipped'
            return await asyncio.to_thread(self._submit,relay,message)
        finally:
            await asyncio.to_thread(self._close,relay)

    def _submit(self, relay, message):
        try:
            if self.still_enabled and not self.still_enabled():
                return 'failed'
        except Exception:
            return 'failed'
        try:
            code = relay.submit(message)
            if type(code) is int:
                if code == 250:
                    return 'sent'
                if 400 <= code < 600:
                    return 'failed'
            return 'unknown'
        except Exception:
            return 'unknown'

    @staticmethod
    def _close(relay):
        try:
            relay.close()
        except Exception:
            # Disconnect after acknowledgement cannot retract acceptance.
            pass


@dataclass(frozen=True)
class Review:
    nonce: str
    warning: str = '原邮件可能已送达。确认后仅可人工重发一次。'


class DeliveryLedger:
    """Shares the notice connection and transaction. Single owner, serial use."""
    def __init__(self, db, clock, admin):
        self.db, self.clock, self.admin = db, clock, admin
        self.pending = {}
        db.executescript("""
            CREATE TABLE IF NOT EXISTS notice_message(
                event INTEGER PRIMARY KEY REFERENCES notice(id),
                subject TEXT NOT NULL, body TEXT NOT NULL, late_at INTEGER);
            CREATE TABLE IF NOT EXISTS delivery_attempt(
                id INTEGER PRIMARY KEY, event INTEGER NOT NULL REFERENCES notice(id),
                mode TEXT NOT NULL, actor TEXT NOT NULL, at INTEGER NOT NULL,
                outcome TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS attempts_by_event ON delivery_attempt(event);
            CREATE UNIQUE INDEX IF NOT EXISTS one_manual
                ON delivery_attempt(event) WHERE mode='manual';
            BEGIN IMMEDIATE;
            UPDATE delivery_attempt SET outcome='unknown' WHERE outcome='sending';
            UPDATE notice SET delivery='unknown' WHERE delivery='sending';
            COMMIT;
        """)

    def audit(self, event):
        rows = self.db.execute("""SELECT mode,actor,at,outcome FROM delivery_attempt
                                  WHERE event=? ORDER BY id""",(event,))
        return [dict(zip(('mode','actor','at','outcome'),row)) for row in rows]

    def eligible(self, event, expected, subscriptions):
        row = self.db.execute("""
            SELECT n.kind FROM notice n
            JOIN notice_message m ON n.id=m.event
            WHERE n.id=? AND n.closed IS NULL AND n.delivery=?
            AND NOT EXISTS (SELECT 1 FROM delivery_attempt WHERE event=n.id AND mode='manual')
        """,(event,expected)).fetchone()
        return row is not None and row[0] in subscriptions

    def claim(self, event, mode):
        actor = 'admin' if mode == 'manual' else 'system'
        return self.db.execute("""
            INSERT INTO delivery_attempt(event,mode,actor,at,outcome)
            VALUES(?,?,?,?,'sending')
        """,(event,mode,actor,self.clock.now)).lastrowid

    def complete(self, event, attempt, outcome):
        with self.db:
            self.db.execute('UPDATE delivery_attempt SET outcome=? WHERE id=?',(outcome,attempt))
            self.db.execute('UPDATE notice SET delivery=? WHERE id=?',(outcome,event))
        return outcome

    def review(self, event, token, subscriptions):
        if (not self.admin or not self.admin.valid(token)
                or not self.eligible(event,'unknown',subscriptions)):
            raise PermissionError
        review = Review(secrets.token_urlsafe(24))
        self.pending[event] = (token,review.nonce,self.clock.now+300)
        return review

    def confirm(self, event, token, nonce, confirmed):
        record = self.pending.get(event)
        if (confirmed is not True or not self.admin or not self.admin.valid(token)
                or not record or record[:2] != (token,nonce) or self.clock.now >= record[2]):
            raise PermissionError
        del self.pending[event]

    def cancel(self, event, token, nonce):
        record = self.pending.get(event)
        if not record or record[:2] != (token,nonce):
            raise PermissionError
        del self.pending[event]

"""Local SMTP settings. No network provider or key provisioning."""
import re
import secrets
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .config import Config, Conflict, Invalid
from .delivery import SMTPDelivery
from .notices import Message
from .smtp_vault import SMTPVault, VaultError, Snapshot


EMAIL_RE = re.compile(r'[a-zA-Z0-9_+.%-]+@[a-zA-Z0-9.-]+')


def parse_recipients(raw: str) -> list[str]:
    """Split comma-separated recipients (ASCII or Chinese comma), dedupe preserving order."""
    seen = set()
    result = []
    for part in re.split(r'[,，]', raw or ''):
        addr = part.strip()
        if not addr:
            continue
        key = addr.lower()
        if key not in seen:
            seen.add(key)
            result.append(addr)
    return result


class MailConfig(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, frozen=True)
    host: str = Field(default='', max_length=253)
    port: int = Field(default=587, ge=1, le=65535)
    username: str = Field(default='', max_length=254)
    sender: str = Field(default='', max_length=254)
    recipient: str = Field(default='', max_length=1024)
    enabled: bool = False
    tls: bool = True
    renew: bool = False
    expired: bool = False
    storage: bool = False
    credential_ref: Literal['smtp:primary'] = 'smtp:primary'

    @classmethod
    def parse(cls, values):
        try:
            cfg = cls.model_validate(values)
        except ValidationError:
            raise Invalid from None
        if cfg.host and not all(re.fullmatch(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?', part)
                                for part in cfg.host.split('.')):
            raise Invalid
        if cfg.sender and not EMAIL_RE.fullmatch(cfg.sender):
            raise Invalid
        recipients = parse_recipients(cfg.recipient) if cfg.recipient else []
        if cfg.recipient and not recipients:
            raise Invalid
        if len(recipients) > 20 or any(not EMAIL_RE.fullmatch(addr) for addr in recipients):
            raise Invalid
        if (not cfg.tls or (cfg.username and not cfg.username.isprintable())
                or cfg.enabled and not all((cfg.host,cfg.sender,recipients,cfg.username.strip()))):
            raise Invalid
        return cfg


LEGACY_MAIL = {
    'smtp_host':'host', 'smtp_port':'port', 'smtp_username':'username',
    'notification_email':'recipient', 'notification_email_from':'sender',
}


def preview_mail(fields):
    if (not isinstance(fields,dict) or not fields.keys() & LEGACY_MAIL.keys()
            or fields.keys() - LEGACY_MAIL.keys() - {'smtp_no_tls'}
            or type(fields.get('smtp_no_tls', False)) is not bool):
        raise Invalid
    # Never inherit activation, subscriptions or credentials from either source.
    cfg = MailConfig.parse({target:fields[key] for key,target in LEGACY_MAIL.items() if key in fields})
    return dict(settings=cfg.model_dump(exclude={'credential_ref'}),
                tls_warning=fields.get('smtp_no_tls', False))


FIELDS = {
    'smtp-save': {'settings'}, 'smtp-review': set(), 'smtp-password': {'password'},
    'smtp-cancel': {'nonce'}, 'smtp-replace': {'password','confirmed','nonce'}, 'smtp-test': set(),
}


class SMTPSettings:
    def __init__(self, root, admin, key, prepare, notices):
        self.config = Config(root/'smtp.toml',MailConfig)
        self.vault = SMTPVault(root,key,admin) if key is not None else None
        from .smtp_transport import prepare_starttls
        self.simulator = prepare is not None and prepare is not prepare_starttls
        self.prepare, self.notices = prepare, notices
        self.review_version = None

        if notices is not None:
            notices.db.execute("""CREATE TABLE IF NOT EXISTS smtp_binding(
                id INTEGER PRIMARY KEY CHECK(id=1), revision TEXT NOT NULL,
                host TEXT NOT NULL, username TEXT NOT NULL, port INTEGER NOT NULL)""")

    @staticmethod
    def _target(settings):
        return (settings['host'].lower(),settings['username'],settings['port'])

    def _remember(self, revision, settings):
        if self.notices is not None:
            with self.notices.db:
                self.notices.db.execute("INSERT OR REPLACE INTO smtp_binding VALUES(1,?,?,?,?)",
                                        (revision,*self._target(settings)))

    def refresh(self):
        snap = self.config.read()
        cfg = snap.task or MailConfig()
        credential = self.vault.inspect() if self.vault else Snapshot('key_unavailable')
        settings = cfg.model_dump(exclude={'credential_ref'})
        status = credential.status
        if status == 'ready' and self.notices is not None:
            saved = self.notices.db.execute(
                "SELECT host,username,port FROM smtp_binding WHERE revision=?",(credential.revision,)
            ).fetchone()
            if saved != self._target(settings):
                status = 'target_changed'
        active = (cfg.enabled and not snap.repair and status == 'ready'
                  and self.prepare is not None and self.notices is not None)
        if self.notices is not None:
            self._bind(cfg,active,credential.revision)
        return dict(settings=settings,version=snap.version,
                    status=status,revision=credential.revision,repair=snap.repair,
                    active=active, simulator=self.simulator)

    def _bind(self, cfg, active, revision):
        self.notices.enabled = active
        self.notices.subscriptions = frozenset(
            k for k in ('renew','expired','storage','test')
            if active and (k == 'test' or getattr(cfg,k)))
        if 'storage' in self.notices.subscriptions:
            self.notices.subscriptions |= {'deadline','stream_exhausted','incomplete','cleanup_hold','recovered'}
        self.notices.send = None
        if active:
            def prepare():
                # Recheck after waiting behind another submission. Never redirect
                # queued mail or use a configuration that has since been disabled.
                if self.config.read().task != cfg:
                    raise Conflict
                relay = []
                self.vault._consume(lambda raw: relay.append(self.prepare(cfg,raw)), revision=revision)
                return relay[0]
            def still_enabled():
                # The channel or credential can change while negotiating TLS.
                return self.config.read().task == cfg and self.vault.inspect().revision == revision

            self.notices.send = SMTPDelivery(prepare,still_enabled=still_enabled)

    def handle(self, op, data, token):
        if not isinstance(data,dict):
            raise ValueError
        if op == 'smtp-preview' and set(data) == {'fields'}:
            return preview_mail(data['fields'])
        if op == 'smtp-read' and not data:
            return self.refresh()
        fields = FIELDS.get(op)
        if op == 'smtp-test-status' or (op == 'smtp-test' and 'request_id' in data):
            request_id = data.get('request_id')
            if not isinstance(request_id,str) or not re.fullmatch(r'[0-9a-f]{32}',request_id):
                raise ValueError
            if op == 'smtp-test-status':
                if set(data) != {'request_id'}:
                    raise ValueError
                if self.notices is None:
                    raise Conflict
                return dict(delivery=self.notices.test_delivery(request_id))
            fields = {'request_id'}
        if op == 'smtp-save':
            allowed_keys = {'settings', 'version', 'revision'}
            if set(data) not in (allowed_keys, allowed_keys | {'password'}):
                raise ValueError
            fields = {'settings'} | ({'password'} if 'password' in data else set())
        elif fields is None or set(data) != fields | {'version','revision'}:
            raise ValueError
        with self.config.lock:
            state = self.refresh()
            if state['repair'] or any(data[k] != state[k] for k in ('version','revision')):
                raise Conflict
            if op == 'smtp-save':
                fields = data['settings']
                if not isinstance(fields,dict) or fields.keys()!=state['settings'].keys():
                    raise Invalid
                raw_password = data.get('password')
                if raw_password is not None:
                    if not isinstance(raw_password, str) or len(raw_password) > 4096:
                        raise ValueError
                    if raw_password == '':
                        raw_password = None
                cfg = MailConfig.parse(fields)
                previous = self._target(state['settings'])
                target = self._target(fields)
                if raw_password is not None:
                    if not self.vault or not state['revision'] or state['status'] not in ('empty', 'ready', 'target_changed'):
                        raise Conflict
                    try:
                        saved = self.vault.save(token, raw_password, state['revision'])
                    except (VaultError, PermissionError):
                        raise HTTPException(409) from None
                    self.config.save(fields, state['version'])
                    self._remember(saved.revision, fields)
                    self.review_version = None
                    return self.refresh()
                # Without a new password, enabling requires an existing valid credential for the same account.
                if cfg.enabled and (state['status']!='ready' or
                        (previous[:2] != ('','') and previous[:2] != target[:2])):
                    raise Conflict
                self.config.save(fields,state['version'])
                if (state['status']=='ready' and previous != target
                        and (cfg.enabled or previous[:2] == target[:2])):
                    self._remember(state['revision'],fields)
                return self.refresh()
            if not self.vault or not state['revision']:
                raise Conflict
            if op == 'smtp-test':
                if not state['active'] or self.notices is None:
                    raise Conflict
                event = self.notices._record('smtp-test',data.get('request_id') or secrets.token_hex(12),
                        Message('test','PhotoJetty · 邮件通知测试','这是一封由 PhotoJetty 提交的测试通知。'))
                return event
            try:
                if op == 'smtp-review':
                    review = self.vault.review(token)
                    self.review_version = (state['version'],state['revision'])
                    return review
                if op == 'smtp-cancel':
                    self.vault.cancel_review(token,data['nonce'])
                elif op == 'smtp-replace':
                    if self.review_version != (state['version'],state['revision']):
                        raise Conflict
                    saved = self.vault.replace(token,data['nonce'],data['password'],confirmed=data['confirmed'])
                else:
                    if state['status']=='target_changed' and state['settings']['enabled']:
                        raise Conflict
                    saved = self.vault.save(token,data['password'],state['revision'])
                if op != 'smtp-cancel':
                    self._remember(saved.revision,state['settings'])
            except (VaultError, PermissionError):
                raise HTTPException(409) from None
            self.review_version = None
            return self.refresh()

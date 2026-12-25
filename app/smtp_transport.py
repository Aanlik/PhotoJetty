"""TLS/STARTTLS adapter for SMTPDelivery (supports both implicit SSL 465 and STARTTLS 587)."""
from email.message import EmailMessage
from email.policy import SMTP
import smtplib
import ssl


from .smtp_settings import parse_recipients


class _Relay:
    def __init__(self, client, cfg):
        self.client = client
        self.cfg = cfg

    def submit(self, message):
        mail = EmailMessage(policy=SMTP)
        mail['From'] = self.cfg.sender
        mail['To'] = ', '.join(parse_recipients(self.cfg.recipient))
        mail['Subject'] = message.subject
        mail.set_content(message.body, cte='quoted-printable')
        payload = mail.as_bytes()
        try:
            code, _ = self.client.data(payload)
            return code
        except smtplib.SMTPDataError as exc:
            return exc.smtp_code

    def close(self):
        self.client.close()


def prepare_starttls(cfg, raw, *, context=None):
    context = context or ssl.create_default_context()
    if not cfg.tls or not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:
        raise ValueError('tls_required')
    recipients = parse_recipients(cfg.recipient)
    if not recipients:
        raise ValueError('envelope_rejected')
    if cfg.port == 465:
        client = smtplib.SMTP_SSL(
            cfg.host, cfg.port, local_hostname='photojetty.local', timeout=15, context=context
        )
    else:
        client = smtplib.SMTP(
            cfg.host, cfg.port, local_hostname='photojetty.local', timeout=15
        )
    try:
        if cfg.port != 465:
            client.starttls(context=context)
        client.login(cfg.username, raw.decode())
        # No message body has been submitted during envelope negotiation.
        if client.mail(cfg.sender)[0] != 250:
            raise ValueError('envelope_rejected')
        for rcpt in recipients:
            if client.rcpt(rcpt)[0] not in (250, 251):
                raise ValueError('envelope_rejected')
        return _Relay(client, cfg)
    except Exception:
        client.close()
        raise
    finally:
        # smtplib caches login arguments for its authentication callbacks.
        client.password = None

"""Single-purpose SMTP secret store. No key generation or transport.

The deployment supplies an independent read-only 32-byte key file. The settings
layer can expose Snapshot, never the contents of the encrypted envelope.
"""
from contextlib import contextmanager
from dataclasses import dataclass, field
import fcntl
import hmac
import os
from pathlib import Path
import secrets
import stat
import time
import zlib

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

MAGIC = b'PhotoJetty:SMTP:1\x00'
NAME = 'password.enc'
DIRECTORY = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MAX_SECRET = 4096
HEADER = len(MAGIC) + 16 + 4


def managed_key(directory: Path):
    """Only the fnOS package uses the dedicated read-only secrets directory."""
    try:
        if directory.is_symlink() or not os.statvfs(directory).f_flag & os.ST_RDONLY:
            return None
        with open('/proc/self/mountinfo') as mounts:
            if not any(line.split()[4]==str(directory) for line in mounts):
                return None
        return directory/'photojetty-smtp'
    except OSError:
        pass
    return None


class _Denied(PermissionError):
    pass


class VaultError(Exception):
    """Public failure codes only; never attach a filesystem or library exception."""


@dataclass(frozen=True)
class Snapshot:
    status: str
    revision: str | None = None


@dataclass(frozen=True)
class Replacement:
    nonce: str = field(repr=False)
    warning: str = '请优先恢复原密钥。确认后将永久弃用原 SMTP 凭据。'


def _read_at(directory, name, mode, limit):
    fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
    with os.fdopen(fd,'rb') as stream:
        st = os.fstat(fd)
        if (not stat.S_ISREG(st.st_mode) or st.st_nlink != 1 or st.st_uid != os.geteuid()
                or stat.S_IMODE(st.st_mode) != mode or st.st_size > limit):
            raise VaultError('unsafe_file')
        data = stream.read(limit+1)
        if len(data) != st.st_size:
            raise VaultError('file_changed')
        return data


def _header(key):
    # An authenticated key identifier distinguishes a damaged payload under
    # the same key from a deliberate change of key during recovery.
    prefix = MAGIC + hmac.digest(key, b'PhotoJetty SMTP key id', 'sha256')[:16]
    # CRC only detects accidental damage to the identifier before recovery.
    # GCM authenticates the entire header, including this check.
    return prefix + zlib.crc32(prefix).to_bytes(4,'big')


def _intact_header(blob):
    return (len(blob) >= HEADER and blob.startswith(MAGIC) and
            zlib.crc32(blob[:HEADER-4]).to_bytes(4,'big') == blob[HEADER-4:HEADER])


def _decrypt(key, blob):
    if len(blob) <= HEADER+12+16 or not hmac.compare_digest(blob[:HEADER],_header(key)):
        raise VaultError('unreadable')
    try:
        return AESGCM(key).decrypt(blob[HEADER:HEADER+12],blob[HEADER+12:],blob[:HEADER])
    except InvalidTag:
        raise VaultError('unreadable') from None


def _revision(key, blob):
    # Bind optimistic writes and manual approvals to both the key and envelope.
    return hmac.digest(key,b'PhotoJetty SMTP revision:' +
                           (b'empty' if blob is None else b'file:'+blob),'sha256').hex()


def _snapshot(key, blob):
    revision = _revision(key,blob)
    if blob is None:
        return Snapshot('empty',revision)
    try:
        _decrypt(key,blob)
    except VaultError:
        return Snapshot('unreadable',revision)
    return Snapshot('ready',revision)


class SMTPVault:
    def __init__(self, state: Path, key_file: Path, admin):
        self.state, self.key_file, self.admin = state, key_file, admin
        self._pending = None
        self._damaged_key = None

    def _authorize(self, token):
        if not self.admin.valid(token):
            raise _Denied('admin_required')

    def _key(self):
        try:
            if self.key_file.resolve().is_relative_to(self.state.resolve()):
                raise VaultError('key_unavailable')
            key = _read_at(None,self.key_file,0o400,32)
            if len(key)==32 and len(set(key))>1:
                return key
        except (OSError, RuntimeError, VaultError):
            pass
        raise VaultError('key_unavailable')

    @contextmanager
    def _locked(self):
        self._key()  # Missing keys must not trigger even first-use initialization.
        try:
            root = os.open(self.state,DIRECTORY)
            try:
                try:
                    os.mkdir('smtp',0o700,dir_fd=root)
                except FileExistsError:
                    pass
                fd = os.open('smtp',DIRECTORY,dir_fd=root)
            finally:
                os.close(root)
            try:
                st = os.fstat(fd)
                if st.st_uid != os.geteuid() or stat.S_IMODE(st.st_mode)!=0o700:
                    raise VaultError('unsafe_directory')
                fcntl.flock(fd,fcntl.LOCK_EX)
                yield fd,self._key(),self._blob(fd)
            finally:
                os.close(fd)
        except _Denied:
            raise
        except OSError:
            raise VaultError('storage_error') from None

    @staticmethod
    def _blob(fd):
        try:
            return _read_at(fd,NAME,0o600,HEADER+12+16+MAX_SECRET)
        except FileNotFoundError:
            return None

    def inspect(self):
        try:
            with self._locked() as (_,key,blob):
                return _snapshot(key,blob)
        except VaultError as error:
            return Snapshot(str(error))

    def _consume(self, consumer, *, revision=None):
        """Internal transport boundary only; do not forward callback results."""
        with self._locked() as (_,key,blob):
            if blob is None:
                raise VaultError('empty')
            if revision is not None and _revision(key,blob) != revision:
                raise VaultError('conflict')
            raw = _decrypt(key,blob)
        try:
            consumer(raw)
            return
        except Exception:
            # Provider diagnostics can contain plaintext. Leave the exception
            # handler before raising a fixed error so no cause is chained.
            pass
        raise VaultError('consumer_failed')

    def save(self, token, password, revision):
        self._authorize(token)
        with self._locked() as (fd,key,blob):
            current = _snapshot(key,blob)
            if current.status == 'unreadable':
                raise VaultError('restore_original_key')
            if revision != current.revision:
                raise VaultError('conflict')
            return self._commit(fd,key,blob,token,password)

    def review(self, token):
        self._authorize(token)
        with self._locked() as (_,key,blob):
            current = _snapshot(key,blob)
            if current.status != 'unreadable' or blob.startswith(_header(key)):
                raise VaultError('replacement_key_required')
            # No intact identifier: never infer rotation just from broken bytes.
            # Require an observed key change in this process before approval.
            if not _intact_header(blob) and self._damaged_key is None:
                self._damaged_key = _header(key)
            if not _intact_header(blob) and self._damaged_key == _header(key):
                raise VaultError('replacement_key_required')
            approval = Replacement(secrets.token_urlsafe(24))
            self._pending = (token,approval.nonce,current.revision,time.monotonic()+300)
            return approval

    def cancel_review(self, token, nonce):
        self._authorize(token)
        if not self._pending or self._pending[:2] != (token,nonce):
            raise _Denied('confirmation_required')
        self._pending = None

    def replace(self, token, nonce, password, *, confirmed):
        self._authorize(token)
        with self._locked() as (fd,key,blob):
            pending = self._pending
            if (confirmed is not True or not pending or pending[:2] != (token,nonce)
                    or time.monotonic() >= pending[3]):
                raise _Denied('confirmation_required')
            self._pending = None
            current = _snapshot(key,blob)
            if current.status != 'unreadable' or current.revision != pending[2]:
                raise VaultError('conflict')
            saved = self._commit(fd,key,blob,token,password)
            self._damaged_key = None
            return saved

    def _commit(self, fd, key, before, token, password):
        if type(password) is not str or not password or len(password)>MAX_SECRET:
            raise VaultError('invalid_input')
        try:
            raw = password.encode()
        except UnicodeError:
            raise VaultError('invalid_input') from None
        if len(raw)>MAX_SECRET:
            raise VaultError('invalid_input')
        header, nonce = _header(key), secrets.token_bytes(12)
        encrypted = header + nonce + AESGCM(key).encrypt(nonce,raw,header)
        temp = '.pending-' + secrets.token_hex(12)
        output = os.open(temp,os.O_CREAT|os.O_EXCL|os.O_WRONLY,0o600,dir_fd=fd)
        try:
            with os.fdopen(output,'wb') as stream:
                stream.write(encrypted)
                stream.flush()
                os.fsync(stream.fileno())
            staged = _read_at(fd,temp,0o600,len(encrypted))
            if not hmac.compare_digest(_decrypt(key,staged),raw):
                raise VaultError('verification_failed')
            self._authorize(token)
            if self._key()!=key or self._blob(fd)!=before:
                raise VaultError('conflict')
            os.replace(temp,NAME,src_dir_fd=fd,dst_dir_fd=fd)
            os.fsync(fd)
        finally:
            try:
                os.unlink(temp,dir_fd=fd)
            except FileNotFoundError:
                pass
        return _snapshot(key,encrypted)

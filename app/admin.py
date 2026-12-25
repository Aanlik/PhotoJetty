"""Local-only administrator enrolment, no default account or remote setup race."""
import getpass
import os
import secrets
import sys
import tempfile
import threading
import time
from collections import deque
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import VerificationError


class Admin:
    def __init__(self, root: Path):
        self.file = root / 'admin.hash'
        self.hasher = PasswordHasher()
        self.lock = threading.Lock()
        self.failures = deque()
        self.sessions = {}

    def _encode(self, password):
        if not 8 <= len(password) <= 256:
            raise ValueError('管理密码需为 8–256 个字符')
        return self.hasher.hash(password)

    def change(self, current, password):
        with self.lock:
            try:
                self.hasher.verify(self.file.read_text(), current)
            except VerificationError:
                raise ValueError('原管理密码错误') from None
            encoded = self._encode(password)
            with tempfile.NamedTemporaryFile(mode='w',dir=self.file.parent,delete=False) as out:
                temp = Path(out.name)
                try:
                    out.write(encoded)
                    out.flush()
                    os.fsync(out.fileno())
                    os.replace(temp,self.file)
                finally:
                    temp.unlink(missing_ok=True)
            self.sessions.clear()

    def initialize(self, password):
        encoded = self._encode(password)
        try:
            fd = os.open(self.file, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        except FileExistsError:
            raise ValueError('管理员已经初始化') from None
        with os.fdopen(fd, 'w') as out:
            out.write(encoded)

    def login(self, password):
        with self.lock:
            now = time.monotonic()
            while self.failures and self.failures[0] < now - 60:
                self.failures.popleft()
            if len(self.failures) >= 6:
                raise BlockingIOError
            try:
                self.hasher.verify(self.file.read_text(), password)
            except (OSError, VerificationError, ValueError):
                self.failures.append(now)
                return None
            self.failures.clear()
            token = secrets.token_urlsafe(32)
            self.sessions = {token: now + 8 * 3600}
            return token

    def valid(self, token):
        return self.sessions.get(token, 0) > time.monotonic()

    def logout(self, token):
        self.sessions.pop(token, None)


if __name__ == '__main__':
    if not sys.stdin.isatty() or not sys.stderr.isatty():
        raise SystemExit('请在交互终端初始化管理员')
    change = sys.argv[1:] == ['--change']
    if change:
        import fcntl
        lock = os.open('/state',os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(lock,fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise SystemExit('请先停止测试容器再改密')
        current = getpass.getpass('原管理密码：')
    password = getpass.getpass('新管理密码（至少 8 个字符）：')
    if password != getpass.getpass('再次输入：'):
        raise SystemExit('两次密码不一致')
    admin = Admin(Path('/state'))
    try:
        if change:
            admin.change(current,password)
        else:
            admin.initialize(password)
    except ValueError as error:
        raise SystemExit(str(error))
    print('管理密码已更新。' if change else '管理员初始化完成。')

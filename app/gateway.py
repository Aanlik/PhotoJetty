"""fnOS gateway adapter. Only an owner-private Unix listener can assert identity."""
from contextlib import contextmanager
from contextvars import ContextVar
import fcntl
import os
from pathlib import Path
import re
import socket
import stat

from .proxy import Ingress

try:
    from .deployment import GATEWAY_PREFIX as PREFIX
except ImportError:
    PREFIX = '/app/photojetty'
SOCKET = '/run/photojetty/app.sock'


def gateway_socket() -> str:
    from . import deployment
    if getattr(deployment, 'NATIVE_HOST', False):
        appdest = os.environ.get('TRIM_APPDEST', '').strip()
        if not appdest:
            raise ValueError('缺少 TRIM_APPDEST')
        return str(Path(appdest).resolve(strict=True) / 'app.sock')
    return SOCKET


class Gateway:
    def __init__(self, origin):
        self.origin = None if origin == 'auto' else Ingress.configure('127.0.0.1',origin).origin
        self.prefix = PREFIX
        self.actor = ContextVar('gateway_actor',default=None)

    def authorize(self, req):
        scope = req.scope
        if scope.get('server') != (gateway_socket(),None) or req.client is not None:
            return False
        if req.headers.getlist('x-trim-isadmin') != ['true']:
            return False
        users = req.headers.getlist('x-trim-userid')
        if len(users)!=1 or not re.fullmatch(r'[1-9][0-9]{0,9}',users[0]):
            return False
        if scope['path'] != PREFIX and not scope['path'].startswith(PREFIX+'/'):
            return False
        scope['path'] = scope['path'][len(PREFIX):] or '/'
        self.actor.set('fnos:'+users[0])
        return True

    def accepts_origin(self, req):
        origins = req.headers.getlist('origin')
        if self.origin:
            return origins == [self.origin]
        if len(origins) != 1 or req.headers.getlist('sec-fetch-site') != ['same-origin']:
            return False
        try:
            return Ingress.configure('127.0.0.1', origins[0]).origin == origins[0]
        except ValueError:
            return False

    def valid(self, token):
        return token is not None and token == self.actor.get()


@contextmanager
def listener():
    sock_path = gateway_socket()
    path = Path(sock_path)
    directory = os.open(path.parent,os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        info = os.fstat(directory)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError('网关目录必须由运行用户独占，权限 0700')
        fcntl.flock(directory,fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            old = path.lstat()
        except FileNotFoundError:
            pass
        else:
            if not stat.S_ISSOCK(old.st_mode) or old.st_uid != os.getuid():
                raise ValueError('网关路径已占用')
            with socket.socket(socket.AF_UNIX) as check:
                try:
                    check.connect(sock_path)
                except ConnectionRefusedError:
                    path.unlink()
                else:
                    raise ValueError('网关已启动')
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(sock_path)
            try:
                path.chmod(0o600)
                sock.listen()
                yield sock
            finally:
                path.unlink(missing_ok=True)
    finally:
        os.close(directory)

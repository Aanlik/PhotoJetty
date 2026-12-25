"""Operator-only registration of a new, empty archive mount."""
from contextlib import ExitStack
import fcntl
import os
import secrets
import stat
from pathlib import Path
from .deployment import INSTALL_BINDING
from .volume import DIR, Volume, mount_id, writable, matches_mount, storage_paths


def enroll(state, root, *, require_mount=True):
    _register(state,root,require_mount,private=False)


def enroll_gateway(state, root, *, require_mount=True):
    """Explicit first install only. Never adopt a pre-existing state directory."""
    _register(state,root,require_mount,private=True)


def _check_install(volumes):
    expected=b''.join(f'{s.st_dev}:{s.st_ino}:{s.st_ctime_ns}\n'.encode()
                      for s in (os.fstat(fd) for _,_,fd,_ in volumes))
    try:
        fd=os.open(INSTALL_BINDING,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        try:
            info=os.fstat(fd)
            if (stat.S_ISREG(info.st_mode) and info.st_nlink==1 and info.st_uid==os.getuid()
                    and stat.S_IMODE(info.st_mode)==0o600 and os.read(fd,len(expected)+1)==expected):
                return
        finally:
            os.close(fd)
    except OSError:
        pass
    raise OSError('无法确认安装时的状态卷和归档卷，请恢复原挂载及安装记录')


def _register(state,root,require_mount,*,private):
    from . import deployment
    shared = getattr(deployment, 'SHARED_ARCHIVE', False)
    if INSTALL_BINDING and not private:
        raise OSError('此包必须使用网关登记入口')
    with ExitStack() as stack:
        volumes=[]
        for path,name in ((state,'volume.key'),(root,'.photojetty')):
            fd=os.open(path,DIR)
            stack.callback(os.close,fd)
            info=os.fstat(fd)
            if volumes and os.path.samestat(info,volumes[0][3]):
                raise OSError('状态卷与归档卷必须独立')
            strict_private = private and (not shared or path == state)
            if strict_private and (info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o700):
                raise OSError('需要运行用户独占的目录')
            try:
                fcntl.flock(fd,fcntl.LOCK_EX|fcntl.LOCK_NB)
            except BlockingIOError:
                raise BlockingIOError('卷正被占用，请停止服务或等待登记完成') from None
            if require_mount and not matches_mount(path, mount_id(fd)):
                raise OSError('missing mount')
            writable(fd)
            volumes.append((path,name,fd,info))

        # Verify both names after acquiring both locks. Writes stay on the pinned directories.
        for path,name,fd,info in volumes:
            if not os.path.samestat(info,path.lstat()):
                raise OSError('登记目录已变化，请重新核对挂载')
            if (private or path==root) and os.listdir(fd):
                raise OSError('首次登记需要两个空卷' if private else '需要专用空卷')
        if INSTALL_BINDING:
            _check_install(volumes)
        key=secrets.token_bytes(32)
        for _,name,fd,_ in volumes:
            flags=os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW
            with os.fdopen(os.open(name,flags,0o600,dir_fd=fd),'wb') as f:
                f.write(key)
                f.flush()
                os.fsync(f.fileno())
            os.fsync(fd)


def registered_archive(state, root):
    """Before first startup, require both halves of the explicit enrollment."""
    info=state.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid!=os.getuid()
            or stat.S_IMODE(info.st_mode)!=0o700):
        raise SystemExit('状态卷权限异常，请恢复运行用户独占的目录')
    try:
        fd=os.open(state/'volume.key',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
    except FileNotFoundError:
        if not any(state.iterdir()) and root.is_dir() and not any(root.iterdir()):
            raise SystemExit('请先登记独立备份卷，再启动服务') from None
        raise SystemExit('发现保留数据，请恢复原状态卷和归档卷，不要重新登记') from None
    except OSError:
        raise SystemExit('无法读取登记标记，请检查原状态卷和权限') from None
    try:
        info=os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink!=1 or info.st_uid!=os.getuid()
                or stat.S_IMODE(info.st_mode)!=0o600):
            raise SystemExit('登记标记不安全，请检查原状态卷和权限')
        token=os.read(fd,33)
    finally:
        os.close(fd)
    if len(token)!=32:
        raise SystemExit('登记不完整，请恢复原状态卷和归档卷，不要重新登记')
    from . import deployment
    volume=Volume(root,token,private=not getattr(deployment, 'SHARED_ARCHIVE', False))
    # Existing installations keep the status page available during a storage outage.
    if not (state/'runtime.db').exists():
        try:
            volume.check()
        except OSError:
            raise SystemExit('登记不完整或备份卷不可用，请核对原卷、权限和剩余空间') from None
    return volume


if __name__ == '__main__':
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('--gateway',action='store_true')
    options=parser.parse_args()
    if not os.getuid():
        raise SystemExit('不能使用 root')
    register=enroll_gateway if options.gateway else enroll
    try:
        from . import deployment
        candidate = getattr(deployment, 'ARCHIVE_ENGINE', False)
        if candidate and not options.gateway:
            parser.error('archive build requires gateway enrollment')
        state, root = storage_paths()
        register(state, root)
        if candidate:
            import sqlite3
            from contextlib import closing
            from media_match import Staging
            volume = registered_archive(state, root)
            with closing(sqlite3.connect(state/'archive.sqlite')) as db:
                Staging.enroll(volume, db)
    except OSError as exc:
        raise SystemExit(str(exc) if exc.errno is None else '登记失败，请检查挂载和权限') from None
    print('专用备份卷已登记，请启动服务。')

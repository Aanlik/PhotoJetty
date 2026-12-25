"""One explicitly enrolled, dedicated bind mount. Only flat managed children."""
from contextlib import contextmanager
from pathlib import Path
import errno
import hmac
import os
import stat

DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW


def storage_paths():
    from . import deployment
    if getattr(deployment, 'NATIVE_HOST', False):
        pkgvar = os.environ.get('TRIM_PKGVAR', '').strip()
        share = os.environ.get('TRIM_DATA_SHARE_PATHS', '').split(':')[0].strip()
        if not pkgvar or not share:
            raise RuntimeError('原生模式缺少 TRIM_PKGVAR 或 TRIM_DATA_SHARE_PATHS')
        return Path(pkgvar) / 'state-v1', Path(share)
    if getattr(deployment, 'SHARED_ARCHIVE', False):
        return Path('/private/state-v1'), Path('/archive')
    if getattr(deployment, 'PRIVATE_PAIR', False):
        return Path('/private/state-v1'), Path('/private/archive-v1')
    return Path('/state'), Path('/archive')


def matches_mount(path, mid):
    from . import deployment
    anchor = path
    if getattr(deployment, 'SHARED_ARCHIVE', False):
        state, archive = storage_paths()
        if path not in (state, archive):
            return False
        anchor = path.parent if path == state else path
    elif getattr(deployment, 'PRIVATE_PAIR', False):
        if path not in storage_paths():
            return False
        anchor = path.parent
    with open('/proc/self/mountinfo') as mounts:
        return any(row[0] == str(mid) and row[4] == str(anchor)
                   for row in map(str.split, mounts))


def mount_id(fd):
    for line in Path(f'/proc/self/fdinfo/{fd}').read_text().splitlines():
        if line.startswith('mnt_id:'):
            return int(line.split()[1])
    raise OSError('mount unknown')


def marker(fd, name, expected, *, private=False):
    file = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
    try:
        info = os.fstat(file)
        if private and (info.st_uid!=os.getuid() or stat.S_IMODE(info.st_mode)!=0o600):
            raise OSError('unsafe marker permissions')
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or os.read(file, 128) != expected:
            raise OSError('marker mismatch')
    finally:
        os.close(file)


class RootFault(OSError):
    """Only verified root checks can raise a location-wide incident."""
    def __init__(self,reason):
        super().__init__(reason)
        self.reason=reason


class TargetFault(OSError):
    def __init__(self,reason):
        super().__init__(reason)
        self.reason=reason


def writable(fd, *, root=False):
    fs = os.fstatvfs(fd)
    if (fs.f_flag & os.ST_RDONLY or not (os.fstat(fd).st_mode & 0o222)
            or not os.access('.', os.W_OK | os.X_OK, dir_fd=fd)):
        raise RootFault('readonly') if root else TargetFault('target_readonly')
    if fs.f_bavail * fs.f_frsize < 512 * 1024**2:
        raise RootFault('full')


class ManagedTarget:
    """Inspect the pinned directory, not a path that could have been swapped."""
    def __init__(self,fd,guard):
        self.fd=fd
        self.guard=guard

    def __call__(self):
        self.guard()

    def inspect(self,check):
        count=0
        incomplete=False
        def scan(cur_fd, depth):
            nonlocal count, incomplete
            with os.scandir(cur_fd) as entries:
                for index,entry in enumerate(entries):
                    if index and index % 1024 == 0:
                        check()
                    info=entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        if depth >= 4:
                            raise TargetFault('target_guard')
                        try:
                            sub_fd = os.open(entry.name, DIR, dir_fd=cur_fd)
                        except OSError:
                            raise TargetFault('target_guard') from None
                        try:
                            scan(sub_fd, depth + 1)
                        finally:
                            os.close(sub_fd)
                        continue
                    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                        raise TargetFault('target_guard')
                    if depth == 0 and entry.name=='.owner':
                        continue
                    count+=1
                    if entry.name.endswith(('.partial', '.part', '.download')) or not info.st_size:
                        incomplete=True
        scan(self.fd, 0)
        check()
        return count,incomplete


class Volume:
    def __init__(self, root, token, *, require_mount=True, private=False):
        self.private = private
        self.root = root
        self.token = token
        self.require_mount = require_mount

    def check(self):
        if len(self.token) != 32:
            raise RootFault('mount')
        try:
            fd = os.open(self.root, DIR)
        except (FileNotFoundError,NotADirectoryError):
            raise RootFault('mount') from None
        try:
            mid = None
            if self.require_mount:
                mid = mount_id(fd)
                if not matches_mount(self.root, mid):
                    raise RootFault('mount')
            info = os.fstat(fd)
            if self.private and (info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700):
                raise RootFault('mount')
            try:
                marker(fd, '.photojetty', self.token, private=self.private)
            except OSError as exc:
                if isinstance(exc,FileNotFoundError) or exc.errno is None:
                    raise RootFault('mount') from None
                raise
            writable(fd,root=True)
            return mid, info.st_dev, info.st_ino
        finally:
            os.close(fd)

    @contextmanager
    def target(self, name, account, *, checkpoint=None):
        if not name or name.startswith('.') or Path(name).name != name or '/' in name:
            raise OSError('invalid child')
        owner = hmac.digest(self.token, (account + ':' + name).encode(), 'sha256')
        expected = self.check()
        root = os.open(self.root, DIR)
        try:
            info = os.fstat(root)
            if expected != (mount_id(root) if self.require_mount else None, info.st_dev, info.st_ino):
                raise RootFault('mount')
            try:
                os.mkdir(name, mode=0o700, dir_fd=root)
                new = True
            except FileExistsError:
                new = False
            try:
                child = os.open(name, DIR, dir_fd=root)
            except PermissionError:
                raise TargetFault('target_readonly') from None
            except OSError as exc:
                if exc.errno in (errno.ELOOP,errno.ENOTDIR,errno.ENOENT):
                    raise TargetFault('target_guard') from None
                raise
            try:
                if self.require_mount and mount_id(child) != expected[0]:
                    raise TargetFault('target_guard')
                if new:
                    file = os.open('.owner', os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=child)
                    with os.fdopen(file, 'wb') as out:
                        out.write(owner)
                else:
                    try:
                        os.stat('.owner', dir_fd=child, follow_symlinks=False)
                    except PermissionError:
                        raise TargetFault('target_readonly') from None
                    except FileNotFoundError:
                        dup_fd = os.open('.', DIR, dir_fd=child)
                        try:
                            with os.scandir(dup_fd) as entries:
                                found = []
                                for entry in entries:
                                    found.append(entry.name)
                                    if len(found) >= 2:
                                        break
                        finally:
                            os.close(dup_fd)
                        if found == ['.photojetty-staging']:
                            entry_info = os.stat('.photojetty-staging', dir_fd=child, follow_symlinks=False)
                            if (stat.S_ISREG(entry_info.st_mode)
                                    and entry_info.st_nlink == 1
                                    and entry_info.st_size == 0):
                                try:
                                    file = os.open(
                                        '.owner',
                                        os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW,
                                        0o600,
                                        dir_fd=child,
                                    )
                                except PermissionError:
                                    raise TargetFault('target_readonly') from None
                                except FileExistsError:
                                    raise TargetFault('target_guard') from None
                                with os.fdopen(file, 'wb') as out:
                                    out.write(owner)
                                os.unlink('.photojetty-staging', dir_fd=child)
                            else:
                                raise TargetFault('target_not_empty') from None
                        elif found:
                            raise TargetFault('target_not_empty') from None

                def guard():
                    if self.check() != expected:
                        raise RootFault('mount')
                    try:
                        current=os.stat(name,dir_fd=root,follow_symlinks=False)
                        if not os.path.samestat(os.fstat(child),current):
                            raise TargetFault('target_guard')
                        marker(child, '.owner', owner)
                    except PermissionError:
                        raise TargetFault('target_readonly') from None
                    except OSError as exc:
                        if exc.errno in (None,errno.ENOENT,errno.ELOOP):
                            raise TargetFault('target_guard') from None
                        raise
                    writable(child)

                guard()
                target=ManagedTarget(child,guard)
                def preflight():
                    if checkpoint is not None:
                        checkpoint()
                    guard()

                # Permit the engine to resume partial downloads.
                target.inspect(preflight)
                yield target
            finally:
                os.close(child)
        finally:
            os.close(root)

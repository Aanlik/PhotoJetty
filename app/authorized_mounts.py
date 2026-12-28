"""Support for fnOS TRIM_DATA_ACCESSIBLE_PATHS dynamic authorized NAS roots."""
from contextlib import contextmanager
import errno
import hmac
import json
import os
from pathlib import Path
import re
import stat

from .volume import DIR, ManagedTarget, RootFault, TargetFault, marker, writable

ROOT_ID = re.compile(r'^ext-[0-9a-f]{12}$')
MANIFEST_NAME = 'authorized-mounts.json'


_FORBIDDEN_SYSTEM_PREFIXES = tuple(
    Path(p) for p in ('/etc', '/proc', '/sys', '/dev', '/run', '/usr', '/bin', '/sbin', '/root', '/boot')
)


def _is_forbidden_mount_path(cpath: Path, state_resolved: Path) -> bool:
    if cpath == state_resolved or state_resolved in cpath.parents or cpath in state_resolved.parents:
        return True
    for sys_root in _FORBIDDEN_SYSTEM_PREFIXES:
        if cpath == sys_root or sys_root in cpath.parents:
            return True
    return False


def load_mounts(state: Path) -> list[dict]:
    """Read verified authorized mounts written by host-side cmd/config_callback."""
    from . import deployment
    path = state / MANIFEST_NAME
    if not path.is_file() or path.is_symlink():
        return []
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return []
    if not isinstance(data, dict) or data.get('version') != 1:
        return []
    raw_mounts = data.get('mounts')
    if not isinstance(raw_mounts, list):
        return []
    native_host = bool(getattr(deployment, 'NATIVE_HOST', False))
    state_resolved = state.resolve(strict=False)
    nas_base = Path('/mnt/nas')
    result = []
    seen = set()
    for item in raw_mounts:
        if not isinstance(item, dict):
            continue
        mid = item.get('id')
        label = item.get('label')
        host_path = item.get('host_path')
        container_path = item.get('container_path')
        is_native = item.get('native') is True
        is_docker_extra = item.get('docker_extra') is True
        if (not isinstance(mid, str) or not ROOT_ID.fullmatch(mid) or mid in seen
                or not isinstance(label, str) or not label.strip()
                or not isinstance(host_path, str) or not host_path.startswith('/')
                or not isinstance(container_path, str)):
            continue
        if is_native:
            if not native_host or container_path != host_path:
                continue
        elif is_docker_extra:
            if native_host or container_path != host_path:
                continue
        else:
            if container_path != f'/mnt/nas/{mid}':
                continue
        cpath = Path(container_path)
        if not cpath.is_dir() or cpath.is_symlink():
            continue
        try:
            resolved = cpath.resolve(strict=True)
        except OSError:
            continue
        if resolved != cpath or _is_forbidden_mount_path(resolved, state_resolved):
            continue
        if is_docker_extra:
            nas_resolved = nas_base.resolve(strict=False)
            if resolved == nas_resolved or not resolved.is_relative_to(nas_resolved):
                continue
        seen.add(mid)
        result.append({
            'id': mid,
            'label': label.strip(),
            'host_path': host_path,
            'container_path': container_path,
        })
    return result


def _dir_is_empty(dir_fd: int) -> bool:
    dup_fd = os.open('.', DIR, dir_fd=dir_fd)
    try:
        with os.scandir(dup_fd) as entries:
            return next(entries, None) is None
    finally:
        os.close(dup_fd)


_BINDINGS_FILE = 'root-bindings.json'
_ROOT_MARKER = '.photojetty-root'


def _load_bindings(state: Path | None) -> set[str]:
    if state is None:
        return set()
    try:
        data = json.loads((state / _BINDINGS_FILE).read_text(encoding='utf-8'))
        if isinstance(data, list):
            return {x for x in data if isinstance(x, str)}
    except (OSError, ValueError):
        pass
    return set()


def _save_binding(state: Path | None, root_id: str) -> None:
    if state is None:
        return
    bound = _load_bindings(state)
    if root_id in bound:
        return
    bound.add(root_id)
    path = state / _BINDINGS_FILE
    tmp = state / f'.{_BINDINGS_FILE}.tmp'
    tmp.write_text(json.dumps(sorted(bound)), encoding='utf-8')
    os.replace(tmp, path)


def _read_regular_marker(dir_fd: int, name: str) -> bytes | None:
    try:
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=dir_fd)
    except OSError:
        return None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size != 32:
            return None
        data = os.read(fd, 33)
        return data if len(data) == 32 else None
    finally:
        os.close(fd)


def _write_marker_nofollow(dir_fd: int, name: str, data: bytes) -> None:
    fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=dir_fd)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RootFault('mount')
        os.ftruncate(fd, 0)
        os.write(fd, data)
    finally:
        os.close(fd)


class AuthorizedVolume:
    """An externally authorized NAS folder with persistent root-identity binding."""

    def __init__(self, root: Path, token: bytes, *, root_id: str, label: str = '',
                 host_path: str = '', state: Path | None = None):
        self.root = root
        self.token = token
        self.root_id = root_id
        self.label = label or root.name
        self.host_path = host_path or str(root)
        self.state = state
        self.require_mount = False
        self.private = False

    def _root_digest(self) -> bytes:
        return hmac.digest(self.token, ('root:' + self.root_id).encode(), 'sha256')

    def _is_bound(self) -> bool:
        return self.root_id in _load_bindings(self.state)

    def _verify_root_marker(self, fd: int) -> None:
        marker(fd, _ROOT_MARKER, self._root_digest())

    def rebind_root(self) -> None:
        if len(self.token) != 32:
            raise RootFault('mount')
        try:
            fd = os.open(self.root, DIR)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            raise RootFault('mount') from None
        try:
            writable(fd, root=True)
            try:
                _write_marker_nofollow(fd, _ROOT_MARKER, self._root_digest())
            except PermissionError:
                raise RootFault('readonly') from None
            except OSError:
                raise RootFault('mount') from None
        finally:
            os.close(fd)
        _save_binding(self.state, self.root_id)

    def check(self):
        if len(self.token) != 32:
            raise RootFault('mount')
        try:
            fd = os.open(self.root, DIR)
        except (FileNotFoundError, NotADirectoryError, PermissionError):
            raise RootFault('mount') from None
        try:
            info = os.fstat(fd)
            if self._is_bound():
                try:
                    self._verify_root_marker(fd)
                except OSError:
                    raise RootFault('mount') from None
            writable(fd, root=True)
            return None, info.st_dev, info.st_ino
        finally:
            os.close(fd)

    @contextmanager
    def target(self, name, account, *, checkpoint=None):
        if name != '.' and (not name or name.startswith('.') or Path(name).name != name or '/' in name):
            raise OSError('invalid child')
        owner = hmac.digest(self.token, (self.root_id + ':' + account + ':' + name).encode(), 'sha256')
        expected = self.check()
        root = os.open(self.root, DIR)
        try:
            info = os.fstat(root)
            if expected != (None, info.st_dev, info.st_ino):
                raise RootFault('mount')
            if self.state is not None:
                if self._is_bound():
                    try:
                        self._verify_root_marker(root)
                    except OSError:
                        raise RootFault('mount') from None
                else:
                    try:
                        mfd = os.open(_ROOT_MARKER, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=root)
                    except FileExistsError:
                        try:
                            self._verify_root_marker(root)
                        except OSError:
                            raise RootFault('mount') from None
                    except PermissionError:
                        raise RootFault('readonly') from None
                    else:
                        with os.fdopen(mfd, 'wb') as out:
                            out.write(self._root_digest())
                    _save_binding(self.state, self.root_id)
            if name == '.':
                new = False
            else:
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
                if exc.errno in (errno.ELOOP, errno.ENOTDIR, errno.ENOENT):
                    raise TargetFault('target_guard') from None
                raise
            try:
                if os.fstat(child).st_dev != info.st_dev:
                    raise TargetFault('target_guard')
                if new:
                    try:
                        file = os.open('.owner', os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=child)
                    except PermissionError:
                        raise TargetFault('target_readonly') from None
                    with os.fdopen(file, 'wb') as out:
                        out.write(owner)
                else:
                    try:
                        os.stat('.owner', dir_fd=child, follow_symlinks=False)
                    except PermissionError:
                        raise TargetFault('target_readonly') from None
                    except FileNotFoundError:
                        try:
                            file = os.open('.owner', os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600, dir_fd=child)
                        except PermissionError:
                            raise TargetFault('target_readonly') from None
                        except FileExistsError:
                            raise TargetFault('target_guard') from None
                        with os.fdopen(file, 'wb') as out:
                            out.write(owner)
                    else:
                        if name == '.':
                            try:
                                marker(child, '.owner', owner)
                            except OSError as exc:
                                if exc.errno is None:
                                    existing = _read_regular_marker(child, '.owner')
                                    if existing is not None:
                                        candidates = [
                                            hmac.digest(self.token, (account + ':' + self.root.name).encode(), 'sha256'),
                                        ]
                                        for prev_rid in _load_bindings(self.state):
                                            candidates.append(
                                                hmac.digest(
                                                    self.token,
                                                    (prev_rid + ':' + account + ':' + self.root.name).encode(),
                                                    'sha256',
                                                )
                                            )
                                        if any(hmac.compare_digest(existing, cand) for cand in candidates):
                                            try:
                                                _write_marker_nofollow(child, '.owner', owner)
                                            except PermissionError:
                                                raise TargetFault('target_readonly') from None
                                            except OSError:
                                                raise TargetFault('target_guard') from None

                def guard():
                    if self.check() != expected:
                        raise RootFault('mount')
                    try:
                        current = os.stat(name, dir_fd=root, follow_symlinks=False)
                        if (not os.path.samestat(os.fstat(child), current)
                                or os.fstat(child).st_dev != expected[1]):
                            raise TargetFault('target_guard')
                        marker(child, '.owner', owner)
                    except PermissionError:
                        raise TargetFault('target_readonly') from None
                    except OSError as exc:
                        if exc.errno in (None, errno.ENOENT, errno.ELOOP):
                            raise TargetFault('target_guard') from None
                        raise
                    writable(child)

                guard()
                target = ManagedTarget(child, guard)

                def preflight():
                    if checkpoint is not None:
                        checkpoint()
                    guard()

                target.inspect(preflight)
                yield target
            finally:
                os.close(child)
        finally:
            os.close(root)


def probe_permission(volume) -> dict:
    try:
        volume.check()
        fd = os.open(volume.root, DIR)
    except OSError as exc:
        reason = getattr(exc, 'reason', None)
        if reason == 'mount' and isinstance(volume, AuthorizedVolume) and volume._is_bound():
            try:
                fd = os.open(volume.root, DIR)
            except OSError:
                fd = None
            if fd is not None:
                try:
                    writable(fd, root=True)
                    fs = os.fstatvfs(fd)
                    return {
                        'ok': False,
                        'writable': True,
                        'needs_rebind': True,
                        'free_bytes': int(fs.f_bavail * fs.f_frsize),
                        'total_bytes': int(fs.f_blocks * fs.f_frsize),
                        'reason': '目录中的归属标记（.photojetty-root）已缺失或变更。如确认是本人手动清理了目录，请点击「重新绑定目录」恢复。',
                    }
                except OSError:
                    pass
                finally:
                    os.close(fd)
        msg = {
            'readonly': '目录当前为只读状态，请在飞牛「应用权限」中改为「读写」。',
            'full': '可用空间不足 512 MB，请先清理空间。',
            'mount': '目录挂载或归属标记校验失败，请检查挂载状态。',
        }.get(reason, '无法访问目录，请检查挂载与读写权限。')
        return {'ok': False, 'writable': False, 'needs_rebind': False, 'free_bytes': 0, 'total_bytes': 0, 'reason': msg}
    try:
        fs = os.fstatvfs(fd)
        free_bytes = int(fs.f_bavail * fs.f_frsize)
        total_bytes = int(fs.f_blocks * fs.f_frsize)
        is_writable = bool(not (fs.f_flag & os.ST_RDONLY) and os.access('.', os.R_OK | os.W_OK | os.X_OK, dir_fd=fd))
        return {
            'ok': is_writable and free_bytes >= 512 * 1024**2,
            'writable': is_writable,
            'needs_rebind': False,
            'free_bytes': free_bytes,
            'total_bytes': total_bytes,
            'reason': None if is_writable else '目录当前不可写，请在飞牛「应用权限」中授予「读写」权限。',
        }
    finally:
        os.close(fd)


class NoDefaultVolume:
    """Placeholder when deployment has no default shared archive folder (fnOS native mode)."""

    is_placeholder = True
    require_mount = False
    private = False
    root = None

    def __init__(self, token: bytes):
        self.token = token

    def check(self):
        raise RootFault('mount')


def list_roots(default_volume, state: Path, default_label: str) -> list[dict]:
    from . import deployment
    roots = []
    if not getattr(default_volume, 'is_placeholder', False):
        if getattr(deployment, 'NATIVE_HOST', False):
            default_host_path = str(default_volume.root)
        else:
            default_host_path = '/vol1/@appshare/PhotoJetty-V1' if 'PhotoJetty-V1' in default_label else str(default_volume.root)
        roots.append({
            'id': 'default',
            'label': default_label,
            'host_path': default_host_path,
            'container_path': str(default_volume.root),
            'permission': probe_permission(default_volume),
        })
    for m in load_mounts(state):
        vol = AuthorizedVolume(Path(m['container_path']), default_volume.token,
                               root_id=m['id'], label=m['label'], host_path=m['host_path'],
                               state=state)
        roots.append({
            'id': m['id'],
            'label': m['label'],
            'host_path': m['host_path'],
            'container_path': m['container_path'],
            'permission': probe_permission(vol),
        })
    return roots


def resolve_volume(root_id: str | None, default_volume, state: Path):
    if not root_id or root_id == 'default':
        if getattr(default_volume, 'is_placeholder', False):
            raise RootFault('mount')
        return default_volume
    if not ROOT_ID.fullmatch(root_id):
        raise RootFault('mount')
    for m in load_mounts(state):
        if m['id'] == root_id:
            return AuthorizedVolume(Path(m['container_path']), default_volume.token,
                                    root_id=m['id'], label=m['label'], host_path=m['host_path'],
                                    state=state)
    raise RootFault('mount')

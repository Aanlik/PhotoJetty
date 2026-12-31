"""Preview and safely clean up verified trial-* backup directories."""
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import time

TRIAL_DIR = re.compile(r'^trial-[0-9a-f]{24}$')
_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MAX_DEPTH = 4


def _has_owner_marker(dir_fd: int, *, volume=None, name: str | None = None,
                      valid_accounts: set[str] | None = None) -> bool:
    try:
        fd = os.open('.owner', os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=dir_fd)
    except OSError:
        return False
    try:
        info = os.fstat(fd)
        if not (stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size == 32):
            return False
        if volume is not None and name is not None and valid_accounts is not None:
            if not valid_accounts:
                return False
            raw = os.read(fd, 64)
            prefix = (volume.root_id + ':') if getattr(volume, 'root_id', None) else ''
            return any(
                secrets.compare_digest(
                    raw,
                    hmac.digest(volume.token, (prefix + acc + ':' + name).encode(), 'sha256'),
                )
                for acc in valid_accounts
            )
        return True
    finally:
        os.close(fd)


def _open_verified_root(volume) -> int:
    expected = volume.check()
    root_fd = os.open(volume.root, _DIR_FLAGS)
    info = os.fstat(root_fd)
    if (info.st_dev, info.st_ino) != (expected[1], expected[2]):
        os.close(root_fd)
        raise OSError('root changed during trial operation')
    return root_fd


def _proof(info):
    return (info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
            info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _snapshot(fd, depth=0):
    """Pin each directory while enumerating. Never follow links or cross devices."""
    before = _proof(os.fstat(fd))
    entries = {}
    for name in sorted(os.listdir(fd)):
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        proof = _proof(info)
        children = None
        if stat.S_ISDIR(info.st_mode):
            if depth >= MAX_DEPTH or info.st_dev != before[0]:
                raise ValueError('unsafe directory')
            child = os.open(name, _DIR_FLAGS, dir_fd=fd)
            try:
                actual, children = _snapshot(child, depth + 1)
                if actual != proof:
                    raise ValueError('directory changed')
            finally:
                os.close(child)
        elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError('unsafe file')
        entries[name] = (proof, children)
    if _proof(os.fstat(fd)) != before:
        raise ValueError('directory changed')
    return before, entries


def _revision(tree):
    return hashlib.blake2b(json.dumps(tree, ensure_ascii=True).encode(), digest_size=24).hexdigest()


def _stats(tree, *, root=False):
    proof, entries = tree
    count = size = 0
    modified = proof[5]
    for name, (entry, children) in entries.items():
        if root and name == ".owner":
            continue
        if children is None:
            count += 1
            size += entry[4]
            modified = max(modified, entry[5])
        else:
            n, total, latest = _stats((entry, children))
            count += n
            size += total
            modified = max(modified, latest)
    return count, size, modified


def _inspect(fd, name, volume, valid_accounts):
    if not _has_owner_marker(fd, volume=volume, name=name, valid_accounts=valid_accounts):
        raise ValueError('invalid owner')
    tree = _snapshot(fd)
    if '.owner' not in tree[1]:
        raise ValueError('missing owner')
    count, size, modified = _stats(tree, root=True)
    return tree, dict(name=name, file_count=count, total_bytes=size,
                      modified_at=modified // 1_000_000_000, revision=_revision(tree))


def _remove_snapshot(fd, tree, *, root=False):
    """Remove only enumerated entries. Preserve the owner marker until all data is gone."""
    proof, entries = tree
    if _proof(os.fstat(fd)) != proof:
        raise ValueError('directory changed')
    for name, (expected, children) in entries.items():
        if root and name == '.owner':
            continue
        if _proof(os.stat(name, dir_fd=fd, follow_symlinks=False)) != expected:
            raise ValueError('entry changed')
        if children is None:
            os.unlink(name, dir_fd=fd)
        else:
            child = os.open(name, _DIR_FLAGS, dir_fd=fd)
            try:
                _remove_snapshot(child, (expected, children))
                if not os.path.samestat(os.fstat(child), os.stat(name, dir_fd=fd, follow_symlinks=False)):
                    raise ValueError('directory replaced')
                os.rmdir(name, dir_fd=fd)
            finally:
                os.close(child)
    if root:
        if os.listdir(fd) != ['.owner'] or _proof(os.stat('.owner', dir_fd=fd, follow_symlinks=False)) != entries['.owner'][0]:
            raise ValueError('directory changed')
        os.unlink('.owner', dir_fd=fd)


def preview_trials(volume, *, valid_accounts: set[str] | None = None,
                   protected_folders: set[str] | None = None, blocked=None) -> list[dict]:
    """List verifiable trial-<24hex> directories inside volume.root."""
    protected = {f.casefold() for f in (protected_folders or ())}
    root_fd = _open_verified_root(volume)
    try:
        results = []
        with os.scandir(root_fd) as entries:
            for entry in entries:
                if not TRIAL_DIR.fullmatch(entry.name):
                    continue
                if entry.name.casefold() in protected or (blocked and blocked(entry.name)):
                    continue
                try:
                    fd = os.open(entry.name, _DIR_FLAGS, dir_fd=root_fd)
                    try:
                        _, item = _inspect(fd, entry.name, volume, valid_accounts)
                    finally:
                        os.close(fd)
                except (OSError, ValueError):
                    continue
                results.append(item)
        results.sort(key=lambda r: r['modified_at'], reverse=True)
        return results
    finally:
        os.close(root_fd)


def cleanup_trials(volume, names: list[str], *, log_fn=None, revisions: dict[str, str] | None = None,
                   valid_accounts: set[str] | None = None,
                   protected_folders: set[str] | None = None, blocked=None) -> dict:
    """Remove only explicitly selected, verified trial-<24hex> directories."""
    if not isinstance(names, list) or not names or len(names) > 100:
        raise ValueError('invalid trial directory list')
    protected = {f.casefold() for f in (protected_folders or ())}
    unique_names = []
    seen = set()
    for name in names:
        if not isinstance(name, str) or not TRIAL_DIR.fullmatch(name):
            raise ValueError('invalid trial directory name')
        if name not in seen:
            seen.add(name)
            unique_names.append(name)

    root_fd = _open_verified_root(volume)
    removed = []
    skipped = []
    freed_bytes = 0
    freed_files = 0
    try:
        for name in unique_names:
            if name.casefold() in protected or (blocked and blocked(name)):
                skipped.append(name)
                if log_fn:
                    log_fn(f'跳过清理 {name}：目录正被正式任务引用', level='warn', category='delete')
                continue
            try:
                fd = os.open(name, _DIR_FLAGS, dir_fd=root_fd)
                try:
                    tree, item = _inspect(fd, name, volume, valid_accounts)
                    if revisions is not None and revisions.get(name) != item['revision']:
                        raise ValueError('preview changed')
                    dir_files, dir_bytes = item['file_count'], item['total_bytes']
                    _remove_snapshot(fd, tree, root=True)
                    if not os.path.samestat(os.fstat(fd), os.stat(name, dir_fd=root_fd, follow_symlinks=False)):
                        raise ValueError('directory replaced')
                    os.rmdir(name, dir_fd=root_fd)
                finally:
                    os.close(fd)
            except (OSError, ValueError):
                skipped.append(name)
                if log_fn:
                    log_fn(f'未完成清理 {name}：目录已变化、归属不符或读写失败，请重新扫描', level='warn', category='delete')
                continue
            removed.append({'name': name, 'file_count': dir_files, 'total_bytes': dir_bytes})
            freed_bytes += dir_bytes
            freed_files += dir_files
            if log_fn:
                log_fn(
                    f'已清理试备份目录 {name}（删除 {dir_files} 个文件，释放 {dir_bytes} 字节）',
                    level='info',
                    category='delete',
                )
    finally:
        os.close(root_fd)
    return {
        'removed': removed,
        'skipped': skipped,
        'freed_bytes': freed_bytes,
        'freed_files': freed_files,
        'at': int(time.time()),
    }

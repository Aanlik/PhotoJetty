"""Preview and safely clean up verified trial-* backup directories."""
import hmac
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


def _stat_trial_dir(root_fd: int, name: str, *, volume=None,
                    valid_accounts: set[str] | None = None) -> dict | None:
    if not TRIAL_DIR.fullmatch(name):
        return None
    try:
        dir_fd = os.open(name, _DIR_FLAGS, dir_fd=root_fd)
    except OSError:
        return None
    try:
        if not _has_owner_marker(dir_fd, volume=volume, name=name, valid_accounts=valid_accounts):
            return None
        file_count = 0
        total_bytes = 0
        dir_stat = os.fstat(dir_fd)
        modified_at = int(dir_stat.st_mtime)

        def walk(cur_fd: int, depth: int) -> bool:
            nonlocal file_count, total_bytes, modified_at
            with os.scandir(cur_fd) as entries:
                for entry in entries:
                    if depth == 0 and entry.name == '.owner':
                        continue
                    info = entry.stat(follow_symlinks=False)
                    if stat.S_ISDIR(info.st_mode):
                        if depth >= MAX_DEPTH:
                            return False
                        modified_at = max(modified_at, int(info.st_mtime))
                        try:
                            sub_fd = os.open(entry.name, _DIR_FLAGS, dir_fd=cur_fd)
                        except OSError:
                            return False
                        try:
                            if not walk(sub_fd, depth + 1):
                                return False
                        finally:
                            os.close(sub_fd)
                    elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                        file_count += 1
                        total_bytes += int(info.st_size)
                        modified_at = max(modified_at, int(info.st_mtime))
                    else:
                        return False
            return True

        if not walk(dir_fd, 0):
            return None
        return {
            'name': name,
            'file_count': file_count,
            'total_bytes': total_bytes,
            'modified_at': modified_at,
        }
    except OSError:
        return None
    finally:
        os.close(dir_fd)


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
                    info = entry.stat(follow_symlinks=False)
                except OSError:
                    continue
                if not stat.S_ISDIR(info.st_mode):
                    continue
                item = _stat_trial_dir(root_fd, entry.name, volume=volume, valid_accounts=valid_accounts)
                if item is not None:
                    results.append(item)
        results.sort(key=lambda r: r['modified_at'], reverse=True)
        return results
    finally:
        os.close(root_fd)


def cleanup_trials(volume, names: list[str], *, log_fn=None,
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
                dir_fd = os.open(name, _DIR_FLAGS, dir_fd=root_fd)
            except FileNotFoundError:
                skipped.append(name)
                continue
            except OSError:
                skipped.append(name)
                continue
            try:
                if not _has_owner_marker(dir_fd, volume=volume, name=name, valid_accounts=valid_accounts):
                    skipped.append(name)
                    if log_fn:
                        log_fn(f'跳过清理 {name}：缺少有效归属标记 .owner', level='warn', category='delete')
                    continue
                def _validate_tree(cur_fd: int, depth: int) -> tuple[int, int]:
                    files = 0
                    total = 0
                    with os.scandir(cur_fd) as entries:
                        for entry in entries:
                            info = entry.stat(follow_symlinks=False)
                            if stat.S_ISDIR(info.st_mode):
                                if depth >= MAX_DEPTH:
                                    raise ValueError(f'unsafe entry in {name}')
                                try:
                                    sub_fd = os.open(entry.name, _DIR_FLAGS, dir_fd=cur_fd)
                                except OSError:
                                    raise ValueError(f'unsafe entry in {name}') from None
                                try:
                                    sub_files, sub_bytes = _validate_tree(sub_fd, depth + 1)
                                    files += sub_files
                                    total += sub_bytes
                                finally:
                                    os.close(sub_fd)
                            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                                if not (depth == 0 and entry.name == '.owner'):
                                    files += 1
                                    total += int(info.st_size)
                            else:
                                raise ValueError(f'unsafe entry in {name}')
                    return files, total

                def _remove_tree(cur_fd: int, depth: int) -> None:
                    with os.scandir(cur_fd) as entries:
                        names_to_unlink = []
                        subdirs = []
                        for entry in entries:
                            info = entry.stat(follow_symlinks=False)
                            if stat.S_ISDIR(info.st_mode):
                                if depth >= MAX_DEPTH:
                                    raise ValueError(f'unsafe entry in {name}')
                                subdirs.append(entry.name)
                            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                                names_to_unlink.append(entry.name)
                            else:
                                raise ValueError(f'unsafe entry in {name}')
                    for fname in names_to_unlink:
                        os.unlink(fname, dir_fd=cur_fd)
                    for dname in subdirs:
                        sub_fd = os.open(dname, _DIR_FLAGS, dir_fd=cur_fd)
                        try:
                            _remove_tree(sub_fd, depth + 1)
                        finally:
                            os.close(sub_fd)
                        os.rmdir(dname, dir_fd=cur_fd)

                dir_files, dir_bytes = _validate_tree(dir_fd, 0)
                _remove_tree(dir_fd, 0)
            finally:
                os.close(dir_fd)
            os.rmdir(name, dir_fd=root_fd)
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

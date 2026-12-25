"""Host-native entrypoint for fnOS pure native FPK (uses official python312 venv, zero Docker)."""
import os
from pathlib import Path
import secrets
import sys


def _has_existing_state(state: Path) -> bool:
    return any((state / name).exists() for name in ('runtime.db', 'config.toml', 'notices.db', 'admin.hash', 'smtp.toml'))


def _ensure_dirs_and_key(state: Path, archive: Path) -> None:
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not archive.is_dir():
        raise SystemExit(f'共享目录不存在或不可访问：{archive}')
    key_path = state / 'volume.key'
    marker_path = archive / '.photojetty'
    if key_path.is_file():
        if marker_path.exists():
            return
        if _has_existing_state(state) or any(archive.iterdir()):
            raise SystemExit('状态卷已有数据或共享目录非空，但缺少 .photojetty 配对标记，拒绝自动补建')
        key = key_path.read_bytes()
        if len(key) != 32:
            raise SystemExit('state-v1/volume.key 长度异常，拒绝初始化')
        fd = os.open(marker_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as out:
            out.write(key)
        return
    if marker_path.exists():
        raise SystemExit('发现共享目录已有 .photojetty 但缺少 state-v1/volume.key，拒绝覆盖已有归档')
    if _has_existing_state(state) or any(archive.iterdir()):
        raise SystemExit('状态卷已有数据或共享目录非空，但缺少配对标记，拒绝重新初始化')
    key = secrets.token_bytes(32)
    fd1 = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd1, 'wb') as out:
        out.write(key)
    fd2 = os.open(marker_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd2, 'wb') as out:
        out.write(key)


def main() -> None:
    os.umask(0o077)
    appdest = Path(os.environ['TRIM_APPDEST']).resolve()
    pkgvar = Path(os.environ['TRIM_PKGVAR']).resolve()
    share_raw = os.environ.get('TRIM_DATA_SHARE_PATHS', '').split(':')[0].strip()
    if not share_raw:
        raise SystemExit('缺少 TRIM_DATA_SHARE_PATHS')
    state = pkgvar / 'state-v1'
    archive = Path(share_raw).resolve()
    _ensure_dirs_and_key(state, archive)

    # Ensure vendored engine and app are on PYTHONPATH
    engine_src = str(appdest / 'engine' / 'src')
    app_root = str(appdest)
    os.environ['PYTHONPATH'] = os.pathsep.join((engine_src, app_root))
    os.environ.setdefault('TZ', 'Asia/Shanghai')
    os.chdir(appdest)
    if engine_src not in sys.path:
        sys.path.insert(0, engine_src)
    if app_root not in sys.path:
        sys.path.insert(0, app_root)

    # Refresh authorized paths manifest cleanly before starting
    try:
        import gateway_key
        gateway_key.sync_accessible_native(os.environ)
    except Exception as exc:
        print(f'警告：授权目录清单同步失败：{type(exc).__name__}', file=sys.stderr, flush=True)

    args = [
        sys.executable, '-B', '-m', 'app.main',
        '--standalone',
        '--gateway-origin', 'auto',
        '--allow-manual-backup',
        '--enable-scheduler',
        '--enable-smtp',
    ]
    os.execv(sys.executable, args)


if __name__ == '__main__':
    main()

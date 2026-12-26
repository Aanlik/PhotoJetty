"""Host-native entrypoint for fnOS pure native FPK (uses official python312 venv, zero Docker)."""
import os
from pathlib import Path
import secrets
import sys


def _ensure_state_key(state: Path) -> None:
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    key_path = state / 'volume.key'
    if key_path.is_file():
        if len(key_path.read_bytes()) != 32:
            raise SystemExit('state-v1/volume.key 长度异常，拒绝启动')
        return
    key = secrets.token_bytes(32)
    fd = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as out:
        out.write(key)


def main() -> None:
    os.umask(0o077)
    appdest = Path(os.environ['TRIM_APPDEST']).resolve()
    pkgvar = Path(os.environ['TRIM_PKGVAR']).resolve()
    state = pkgvar / 'state-v1'
    _ensure_state_key(state)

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
    sync_err = state / 'mounts-sync-error.txt'
    try:
        import gateway_key
        gateway_key.sync_accessible_native(os.environ)
        sync_err.unlink(missing_ok=True)
    except Exception as exc:
        err_name = type(exc).__name__
        print(f'警告：授权目录清单同步失败：{err_name}', file=sys.stderr, flush=True)
        try:
            fd = os.open(sync_err, os.O_CREAT | os.O_TRUNC | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as out:
                out.write(err_name + '\n')
        except OSError:
            pass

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

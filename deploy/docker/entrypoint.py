"""Standalone universal Docker entrypoint for Synology / QNAP / Unraid / Linux."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile

STATE = Path('/state')
ARCHIVE = Path('/archive')


def _has_existing_state(state: Path) -> bool:
    return any((state / name).exists() for name in ('runtime.db', 'config.toml', 'notices.db', 'admin.hash', 'smtp.toml'))


def _ensure_volume_key() -> None:
    key_path = STATE / 'volume.key'
    marker_path = ARCHIVE / '.photojetty'
    if key_path.is_file():
        if marker_path.exists():
            return
        if _has_existing_state(STATE) or any(ARCHIVE.iterdir()):
            raise SystemExit('状态卷已有数据或归档目录非空，但缺少 /archive/.photojetty 配对标记，拒绝自动补建')
        key = key_path.read_bytes()
        if len(key) != 32:
            raise SystemExit('/state/volume.key 长度异常，拒绝初始化')
        fd = os.open(marker_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'wb') as out:
            out.write(key)
        return
    if marker_path.exists():
        raise SystemExit('发现 /archive/.photojetty 但缺少 /state/volume.key，为保护已有数据拒绝重新初始化')
    if _has_existing_state(STATE) or any(ARCHIVE.iterdir()):
        raise SystemExit('状态卷已有数据或归档目录非空，但缺少配对标记，拒绝重新初始化')
    key = secrets.token_bytes(32)
    fd1 = os.open(key_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd1, 'wb') as out:
        out.write(key)
    fd2 = os.open(marker_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd2, 'wb') as out:
        out.write(key)


def _init_admin_from_env() -> None:
    pw = os.environ.pop('PHOTOJETTY_ADMIN_PASSWORD', '')
    if not pw:
        return
    admin_hash = STATE / 'admin.hash'
    if admin_hash.is_file():
        return
    from app.admin import Admin
    Admin(STATE).initialize(pw)


def _has_symlink_component(path: Path, base: Path) -> bool:
    cur = path
    while cur != base and cur != cur.parent:
        if cur.is_symlink():
            return True
        cur = cur.parent
    return False


def _sync_extra_roots() -> None:
    raw = os.environ.get('PHOTOJETTY_EXTRA_ROOTS', '').strip()
    nas_base = Path('/mnt/nas')
    try:
        base_resolved = nas_base.resolve(strict=True)
    except OSError:
        base_resolved = nas_base.resolve(strict=False)
    mounts = []
    seen = set()
    if raw and not nas_base.is_symlink():
        for part in raw.split(':'):
            part = part.strip()
            if not part or not part.startswith('/mnt/nas/') or '..' in Path(part).parts:
                continue
            raw_path = Path(part)
            if raw_path.is_symlink() or _has_symlink_component(raw_path, nas_base):
                continue
            try:
                resolved = raw_path.resolve(strict=True)
            except OSError:
                continue
            if (not resolved.is_dir() or resolved == base_resolved
                    or not resolved.is_relative_to(base_resolved)):
                continue
            text = str(resolved)
            mid = 'ext-' + hashlib.sha256(text.encode('utf-8')).hexdigest()[:12]
            if mid in seen:
                continue
            seen.add(mid)
            mounts.append({
                'id': mid,
                'label': resolved.name,
                'host_path': text,
                'container_path': text,
                'docker_extra': True,
            })
    manifest = STATE / 'authorized-mounts.json'
    payload = json.dumps({'version': 1, 'mounts': mounts}, ensure_ascii=False, indent=2) + '\n'
    with tempfile.NamedTemporaryFile(mode='w', dir=STATE, delete=False, encoding='utf-8') as f:
        tmp = Path(f.name)
        try:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, manifest)
        finally:
            tmp.unlink(missing_ok=True)


def main() -> None:
    os.umask(0o077)
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    ARCHIVE.mkdir(mode=0o700, parents=True, exist_ok=True)
    _ensure_volume_key()
    _init_admin_from_env()
    _sync_extra_roots()
    args = [
        sys.executable, '-B', '-m', 'app.main',
        '--standalone',
        '--allow-manual-backup',
        '--enable-scheduler',
        '--enable-smtp',
    ]
    trusted_proxy = os.environ.get('PHOTOJETTY_TRUSTED_PROXY', '').strip()
    external_origin = os.environ.get('PHOTOJETTY_EXTERNAL_ORIGIN', '').strip()
    allow_http = os.environ.get('PHOTOJETTY_ALLOW_HTTP', '').strip().lower() in ('1', 'true', 'yes')
    if trusted_proxy or external_origin:
        if not (trusted_proxy and external_origin):
            raise SystemExit('反向代理模式需同时设置 PHOTOJETTY_TRUSTED_PROXY 与 PHOTOJETTY_EXTERNAL_ORIGIN')
        args.extend(['--trusted-proxy', trusted_proxy, '--external-origin', external_origin])
    elif allow_http:
        args.append('--allow-http')
    os.execv(sys.executable, args)


if __name__ == '__main__':
    main()

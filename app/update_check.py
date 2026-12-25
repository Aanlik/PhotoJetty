"""Built-in GitHub Release update checker (read-only; never mutates installed files)."""
import json
import re
import threading
import time
import urllib.request

REPO_URL = 'https://github.com/Aanlik/PhotoJetty'
RELEASES_URL = 'https://github.com/Aanlik/PhotoJetty/releases'
LATEST_API_URL = 'https://api.github.com/repos/Aanlik/PhotoJetty/releases/latest'
CACHE_TTL = 600

_lock = threading.Lock()
_cached_at = 0.0
_cached_version = ''
_cached_payload: dict | None = None


def parse_semver(tag: str) -> tuple[int, int, int] | None:
    match = re.match(r'^v?(\d+)\.(\d+)\.(\d+)(?:[-+].*)?$', (tag or '').strip(), re.IGNORECASE)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def _error_payload(current_version: str, message: str) -> dict:
    return {
        'current_version': current_version,
        'latest_version': '',
        'has_update': False,
        'release_name': '',
        'published_at': '',
        'notes': '',
        'release_url': RELEASES_URL,
        'repo_url': REPO_URL,
        'download_url': None,
        'asset_name': None,
        'asset_size': 0,
        'checked_at': int(time.time()),
        'error': message,
    }


def _parse_release(data: dict, current_version: str) -> dict:
    tag = str(data.get('tag_name') or '').strip()
    latest_version = tag.lstrip('vV')
    cur_t = parse_semver(current_version)
    new_t = parse_semver(latest_version)
    has_update = bool(cur_t and new_t and new_t > cur_t)

    raw_html_url = str(data.get('html_url') or '')
    release_url = raw_html_url if raw_html_url.startswith(REPO_URL + '/') else RELEASES_URL

    download_url = None
    asset_name = None
    asset_size = 0
    for asset in data.get('assets') or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get('name') or '')
        url = str(asset.get('browser_download_url') or '')
        if name.endswith('.fpk') and url.startswith(REPO_URL + '/releases/download/'):
            download_url = url
            asset_name = name
            raw_size = asset.get('size')
            asset_size = int(raw_size) if isinstance(raw_size, int) and raw_size >= 0 else 0
            break

    return {
        'current_version': current_version,
        'latest_version': latest_version,
        'has_update': has_update,
        'release_name': str(data.get('name') or tag or latest_version),
        'published_at': str(data.get('published_at') or ''),
        'notes': str(data.get('body') or '').strip()[:8000],
        'release_url': release_url,
        'repo_url': REPO_URL,
        'download_url': download_url,
        'asset_name': asset_name,
        'asset_size': asset_size,
        'checked_at': int(time.time()),
        'error': None,
    }


def check_latest_release(current_version: str, *, force: bool = False) -> dict:
    """Query GitHub Releases API for the latest release metadata with a 10-minute cache."""
    global _cached_at, _cached_version, _cached_payload
    now = time.time()
    with _lock:
        if (not force and _cached_payload is not None
                and _cached_version == current_version
                and now - _cached_at < CACHE_TTL):
            return dict(_cached_payload)
    try:
        req = urllib.request.Request(
            LATEST_API_URL,
            headers={
                'Accept': 'application/vnd.github+json',
                'User-Agent': f'PhotoJetty/{current_version}',
            },
        )
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = json.loads(resp.read(1024 * 1024).decode('utf-8'))
        if not isinstance(data, dict):
            return _error_payload(current_version, 'GitHub 返回格式异常，请稍后重试。')
        payload = _parse_release(data, current_version)
    except (OSError, ValueError, KeyError, TypeError):
        return _error_payload(current_version, '无法连接 GitHub 获取最新版本，请检查 NAS 网络或稍后重试。')
    with _lock:
        _cached_at = time.time()
        _cached_version = current_version
        _cached_payload = dict(payload)
    return payload

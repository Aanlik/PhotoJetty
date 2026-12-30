"""Built-in GitHub Release update checker (read-only; never mutates installed files)."""
import http.client
import json
import re
import socket
import threading
import time
import urllib.error
import urllib.request

REPO_URL = 'https://github.com/Aanlik/PhotoJetty'
RELEASES_URL = 'https://github.com/Aanlik/PhotoJetty/releases'
LATEST_API_URL = 'https://api.github.com/repos/Aanlik/PhotoJetty/releases/latest'
LATEST_WEB_URL = f'{RELEASES_URL}/latest'
CACHE_TTL = 600
REQUEST_TIMEOUT = 12

_lock = threading.Lock()
_cached_at = 0.0
_cached_version = ''
_cached_payload: dict | None = None
_request_sequence = 0


def _ipv4_first_connect(address, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, source_address=None):
    """Prefer IPv4 so side-router setups that only proxy IPv4 do not leak via IPv6."""
    host, port = address
    last_err: OSError | None = None
    try:
        infos = socket.getaddrinfo(host, port, socket.AF_INET, socket.SOCK_STREAM)
    except OSError as exc:
        infos = []
        last_err = exc
    for af, socktype, proto, _canon, sa in infos:
        sock = None
        try:
            sock = socket.socket(af, socktype, proto)
            if timeout is not socket._GLOBAL_DEFAULT_TIMEOUT:
                sock.settimeout(timeout)
            if source_address:
                sock.bind(source_address)
            sock.connect(sa)
            return sock
        except OSError as exc:
            last_err = exc
            if sock is not None:
                sock.close()
    try:
        return socket.create_connection(address, timeout=timeout, source_address=source_address)
    except OSError as exc:
        raise last_err if last_err is not None and not infos else exc


class _IPv4HTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._create_connection = _ipv4_first_connect


class _IPv4HTTPSHandler(urllib.request.HTTPSHandler):
    def https_open(self, req):
        return self.do_open(_IPv4HTTPSConnection, req, context=self._context)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_DEFAULT_OPENER = urllib.request.build_opener(_IPv4HTTPSHandler())
_NO_REDIRECT_OPENER = urllib.request.build_opener(_IPv4HTTPSHandler(), _NoRedirectHandler())


def _open_url(req: urllib.request.Request, *, follow_redirects: bool = True, timeout: int = REQUEST_TIMEOUT):
    opener = _DEFAULT_OPENER if follow_redirects else _NO_REDIRECT_OPENER
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            return opener.open(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise
        except OSError as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(0.4)
    assert last_exc is not None
    raise last_exc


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


def _parse_release(data: dict, current_version: str) -> dict | None:
    tag = str(data.get('tag_name') or '').strip()
    latest_version = tag.lstrip('vV')
    cur_t = parse_semver(current_version)
    new_t = parse_semver(latest_version)
    if cur_t is None or new_t is None:
        return None
    has_update = new_t > cur_t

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


def _fetch_via_web_redirect(current_version: str) -> dict | None:
    """Rate-limit-free fallback via github.com/.../releases/latest redirect location."""
    req = urllib.request.Request(
        LATEST_WEB_URL,
        headers={'User-Agent': f'PhotoJetty/{current_version}'},
    )
    location = ''
    try:
        with _open_url(req, follow_redirects=False) as resp:
            location = str(resp.headers.get('Location') or resp.geturl() or '')
    except urllib.error.HTTPError as exc:
        if exc.code in (301, 302, 303, 307, 308):
            location = str(exc.headers.get('Location') or '')
        else:
            return None
    except OSError:
        return None
    match = re.search(r'/releases/tag/(v?(\d+\.\d+\.\d+))/?$', location.strip())
    if not match:
        return None
    tag = match.group(1)
    latest_version = match.group(2)
    cur_t = parse_semver(current_version)
    if cur_t is None:
        return None
    has_update = tuple(map(int, latest_version.split('.'))) > cur_t
    return {
        'current_version': current_version,
        'latest_version': latest_version,
        'has_update': has_update,
        'release_name': tag,
        'published_at': '',
        'notes': '',
        'release_url': f'{REPO_URL}/releases/tag/{tag}',
        'repo_url': REPO_URL,
        'download_url': None,
        'asset_name': None,
        'asset_size': 0,
        'checked_at': int(time.time()),
        'error': None,
    }


def check_latest_release(current_version: str, *, force: bool = False) -> dict:
    """Query GitHub Releases for the latest metadata (IPv4-first + redirect fallback + 10m cache)."""
    global _cached_at, _cached_version, _cached_payload, _request_sequence
    now = time.time()
    with _lock:
        if (not force and _cached_payload is not None
                and _cached_version == current_version
                and now - _cached_at < CACHE_TTL):
            return dict(_cached_payload)
        _request_sequence += 1
        sequence = _request_sequence
    api_err_msg = '无法连接 GitHub 获取最新版本，请检查 NAS 网络或稍后重试。'
    payload: dict | None = None
    try:
        req = urllib.request.Request(
            LATEST_API_URL,
            headers={
                'Accept': 'application/vnd.github+json',
                'User-Agent': f'PhotoJetty/{current_version}',
            },
        )
        with _open_url(req, follow_redirects=True) as resp:
            data = json.loads(resp.read(1024 * 1024).decode('utf-8'))
        if isinstance(data, dict):
            payload = _parse_release(data, current_version)
        if payload is None:
            api_err_msg = 'GitHub 返回格式异常，请稍后重试。'
    except urllib.error.HTTPError as exc:
        if exc.code == 403:
            api_err_msg = 'GitHub API 出口 IP 触发匿名限流（403），请稍后重试。'
        else:
            api_err_msg = f'GitHub API 返回异常（HTTP {exc.code}），请稍后重试。'
    except (OSError, ValueError, KeyError, TypeError):
        api_err_msg = '连接 GitHub 超时或网络异常，请检查旁路由/代理或稍后重试。'

    if payload is None:
        fallback = _fetch_via_web_redirect(current_version)
        if fallback is None:
            return _error_payload(current_version, api_err_msg)
        payload = fallback

    with _lock:
        if sequence == _request_sequence:
            _cached_at = time.time()
            _cached_version = current_version
            _cached_payload = dict(payload)
    return payload

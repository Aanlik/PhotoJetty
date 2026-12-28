"""Library and primary-library album discovery cache and subprocess runner."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path


def sanitize_diagnostics(value: object) -> dict:
    """Never forward response text, URLs, zone identifiers or account data."""
    if not isinstance(value, dict):
        return {}
    result = {}
    for endpoint in ('private', 'shared'):
        row = value.get(endpoint)
        if not isinstance(row, dict):
            continue
        status = row.get('status')
        if status not in ('ok','denied','shape_error','request_error','catalog_error'):
            continue
        result[endpoint] = {'status': status, **{
            k: row[k] for k in ('returned','errors','deleted','accepted','available','shared','http_status')
            if type(row.get(k)) is int and 0 <= row[k] <= 1_000_000
        }}
    return result


class DiscoveryCache:
    """Caches sanitized library/album discovery results per account in runtime.db."""

    def __init__(self, db):
        self.db = db
        db.execute("""
            CREATE TABLE IF NOT EXISTS discovery_cache(
                account_id TEXT PRIMARY KEY,
                updated_at INTEGER NOT NULL,
                payload_json TEXT NOT NULL
            )
        """)

    def get(self, account_id: str) -> dict | None:
        row = self.db.execute(
            'SELECT updated_at, payload_json FROM discovery_cache WHERE account_id=?',
            (account_id,),
        ).fetchone()
        if not row:
            return None
        try:
            payload = json.loads(row[1])
        except ValueError:
            return None
        return {
            'updated_at': int(row[0]),
            'libraries': payload.get('libraries', []),
            'albums': payload.get('albums', []),
            'diagnostics': sanitize_diagnostics(payload.get('diagnostics')),
        }

    def set(self, account_id: str, libraries: list[str], albums: list[dict], diagnostics: dict | None = None) -> dict:
        now = int(time.time())
        clean_libs = [x for x in libraries if isinstance(x, str) and x.strip() and x.isprintable() and not x.startswith('-')]
        clean_albums = []
        for row in albums:
            if not isinstance(row, dict):
                continue
            name = row.get('name')
            kind = row.get('kind')
            key = row.get('key')
            if not isinstance(name, str) or kind not in ('system', 'user'):
                continue
            if key is not None:
                if (not isinstance(key, str) or not key or len(key) > 128
                        or key != key.strip() or not key.isprintable() or key.startswith('-')):
                    key = None
            clean_albums.append({'name': name, 'kind': kind, 'key': key})
        clean = {'libraries': clean_libs, 'albums': clean_albums, 'diagnostics': sanitize_diagnostics(diagnostics)}
        payload = json.dumps(clean, ensure_ascii=False)
        self.db.execute(
            'INSERT OR REPLACE INTO discovery_cache(account_id, updated_at, payload_json) VALUES(?,?,?)',
            (account_id, now, payload),
        )
        return {'updated_at': now, **clean}


def parse_discovery_output(raw: bytes) -> dict:
    try:
        data = json.loads(raw.decode('utf-8'))
    except (ValueError, UnicodeDecodeError):
        raise ValueError('invalid discovery output') from None
    if not isinstance(data, dict) or data.get('version') != 1:
        raise ValueError('invalid discovery version')
    status = data.get('status')
    if status != 'ok':
        raise RuntimeError(str(status or 'unknown'))
    libraries = data.get('libraries')
    albums = data.get('albums')
    if not isinstance(libraries, list) or not isinstance(albums, list):
        raise ValueError('invalid discovery payload')
    return {'libraries': libraries, 'albums': albums, 'diagnostics': sanitize_diagnostics(data.get('diagnostics'))}


def discover_account(task, session_dir: Path, *, timeout: int = 45) -> dict:
    """Invoke icloudpd.photojetty_albums using an existing session without prompting."""
    env = {
        k: os.environ[k]
        for k in ('PYTHONPATH', 'HOME', 'TZ', 'PYTHONDONTWRITEBYTECODE', 'PYTHONUNBUFFERED')
        if k in os.environ
    }
    args = [
        sys.executable, '-P', '-m', 'icloudpd.photojetty_albums',
        '--domain', task.region,
        '--cookie-directory', str(session_dir),
    ]
    try:
        proc = subprocess.run(
            args,
            input=(task.email + '\n').encode('utf-8'),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=session_dir,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        raise RuntimeError('timeout') from None
    if proc.returncode != 0 and not proc.stdout.strip():
        raise RuntimeError('unknown')
    return parse_discovery_output(proc.stdout)

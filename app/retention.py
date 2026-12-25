"""Configurable day-based retention policy for run logs, events, and notices."""
import json
import os
from pathlib import Path
import tempfile

FILENAME = 'retention.json'
DEFAULT_DAYS = 30
MIN_DAYS = 1
MAX_DAYS = 365


def _valid_days(value) -> int:
    if type(value) is not int or not MIN_DAYS <= value <= MAX_DAYS:
        raise ValueError(f'retention days must be an integer between {MIN_DAYS} and {MAX_DAYS}')
    return value


def load_retention(state: Path) -> dict[str, int]:
    """Read validated retention settings; fall back to defaults if absent or corrupted."""
    defaults = {
        'log_retention_days': DEFAULT_DAYS,
        'notice_retention_days': DEFAULT_DAYS,
    }
    path = state / FILENAME
    if not path.is_file() or path.is_symlink():
        return defaults
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return defaults
    if not isinstance(data, dict):
        return defaults
    out = dict(defaults)
    for key in ('log_retention_days', 'notice_retention_days'):
        raw = data.get(key)
        if type(raw) is int and MIN_DAYS <= raw <= MAX_DAYS:
            out[key] = raw
    return out


def save_retention(state: Path, data: dict) -> dict[str, int]:
    """Validate and atomically persist retention settings inside state/."""
    if not isinstance(data, dict) or set(data) != {'log_retention_days', 'notice_retention_days'}:
        raise ValueError('invalid retention payload')
    cleaned = {
        'log_retention_days': _valid_days(data['log_retention_days']),
        'notice_retention_days': _valid_days(data['notice_retention_days']),
    }
    payload = json.dumps(cleaned, ensure_ascii=False, indent=2) + '\n'
    with tempfile.NamedTemporaryFile(mode='w', dir=state, delete=False, encoding='utf-8') as f:
        tmp = Path(f.name)
        try:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
            os.chmod(tmp, 0o600)
            os.replace(tmp, state / FILENAME)
        finally:
            tmp.unlink(missing_ok=True)
    return cleaned

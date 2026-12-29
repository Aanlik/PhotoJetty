"""Bounded, sanitized per-run operational logs for troubleshooting."""
import json
import re
import time
from typing import NamedTuple

CATEGORIES = frozenset({'download', 'skip', 'delete', 'auth', 'error', 'system'})
LEVELS = frozenset({'info', 'warn', 'error'})

MAX_LOGS_PER_RUN = 500
MAX_BYTES_PER_RUN = 131072
# Managed cleanup runs after download/skip output. Keep part of the same
# per-run budget for its late evidence, including on a very large library.
CLEANUP_LOGS_PER_RUN = 100
CLEANUP_BYTES_PER_RUN = 32768
_TRUNCATED = '日志已达到单次运行上限，后续明细已截断'
_CLEANUP_TRUNCATED = '清理日志已达到单次运行上限，后续明细已截断'
MAX_LINE_LEN = 400
RETAIN_RUNS = 100
MAX_TOTAL_ROWS = 10000

_ANSI = re.compile(r'\x1b\[[0-9;]*[A-Za-z]')
_CTRL = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]')
_EMAIL = re.compile(r'[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}')
_PASSWORD_PROMPT = re.compile(r'iCloud Password for [^\r\n:]*:?', re.IGNORECASE)
_COOKIE_LINE = re.compile(r'(?i)(?<![A-Za-z0-9_])[\'"]?(?:set-cookie|cookie)[\'"]?(\s*[:=]\s*).*')
_SECRET_KV = re.compile(
    r'(?i)([\'"]?(?:x-apple-webauth[^\s:=\'"]*|x-apple-session-token|'
    r'session_token|trust_token|scnt|password|passwd|secret|authorization|dsid)[\'"]?)'
    r'(\s*[:=]\s*)([^\s,;]+)'
)
_MFA_CODE = re.compile(
    r'(?i)((?:\b(?:mfa|otp|2fa|verification|security)\s+code|验证码)\s*[:=]\s*)\d{6}\b'
)
_BARE_MFA_CODE = re.compile(r'^(?:(?:\d{4}-\d\d-\d\d \d\d:\d\d:\d\d )?\w+\s+)?\d{6}$')
_BEARER = re.compile(r'(?i)(bearer\s+)[^\s,;]+')
_LONG_TOKEN = re.compile(r'(?<![A-Za-z0-9_+/=-])[A-Za-z0-9_+/=-]{64,}(?![A-Za-z0-9_+/=-])')
_FILE_EVENT = re.compile(
    r'^(?:\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\s+\w+\s+)?'
    r'(?:Downloaded|Downloading|Deleted|Quarantined|Saved|Removing) (?:/|\./|\.\./)'
)


def sanitize_log_line(text: str, *, email: str | None = None) -> str:
    """Redact credentials, tokens, cookies, MFA codes, and account identifiers from a log line."""
    if not isinstance(text, str):
        text = str(text)
    line = _ANSI.sub('', text)
    line = _CTRL.sub('', line).replace('\r', ' ').replace('\n', ' ').strip()
    line = _PASSWORD_PROMPT.sub('iCloud Password prompt', line)
    line = _BEARER.sub(r'\1<redacted>', line)
    line = _COOKIE_LINE.sub(r'Cookie\1<redacted>', line)
    line = _SECRET_KV.sub(r'\1\2<redacted>', line)
    line = _MFA_CODE.sub(r'\g<1>******', line)
    line = _BARE_MFA_CODE.sub('******', line)
    file_event = _FILE_EVENT.match(line)
    if not file_event:
        if email:
            line = re.sub(re.escape(email), '<email>', line, flags=re.IGNORECASE)
        line = _EMAIL.sub('<email>', line)
        line = _LONG_TOKEN.sub('<token>', line)
    if len(line) > MAX_LINE_LEN:
        line = line[:MAX_LINE_LEN - 1] + '…'
    return line


_LOG_PREFIX = re.compile(
    r'^(?:\d{4}-\d\d-\d\d \d\d:\d\d:\d\d\s+)?'
    r'(DEBUG|INFO|WARNING|WARN|ERROR|CRITICAL)\s+'
)
_DOWNLOAD_TOTAL = re.compile(
    r'^Downloading (?:(\d+)|the first|\?\?\?) \w+(?:,\w+)* '
    r'(?:photos? and videos|photo or video|photos?|videos?) to '
)
_REBUILD_PROGRESS = re.compile(r'^Baseline rebuild progress:\s*(\d+)/(\d+)\s*\(bound\s+(\d+)\)')
_EARLY_STOP = re.compile(r'^Found \d+ consecutive previously downloaded photos\. Exiting')


class LogEvent(NamedTuple):
    level: str
    category: str
    action: str = ''
    values: tuple[int, ...] = ()


def parse_log_event(text: str) -> LogEvent:
    """Parse the level and operation before interpreting any filename or path."""
    message = _ANSI.sub('', text).strip()
    prefix = _LOG_PREFIX.match(message)
    if prefix:
        severity = prefix[1]
        message = message[prefix.end():]
        if severity in ('ERROR', 'CRITICAL'):
            return LogEvent('error', 'error')
        if severity in ('WARNING', 'WARN'):
            return LogEvent('warn', 'delete' if message.startswith(
                ('Cleanup held: ', 'Cleanup deferred: ', 'Cleanup batch interrupted: ')) else 'error')

    if match := _DOWNLOAD_TOTAL.match(message):
        return LogEvent('info', 'system', 'total', (int(match[1]),) if match[1] else ())
    if match := _REBUILD_PROGRESS.match(message):
        return LogEvent('info', 'system', 'rebuild', tuple(map(int, match.groups())))
    if _EARLY_STOP.match(message):
        return LogEvent('info', 'system', 'early_stop')

    if message.startswith('Downloaded '):
        return LogEvent('info', 'download', 'downloaded')
    if message.startswith(('Downloading ', 'Resuming downloading of ', 'Saved ')):
        return LogEvent('info', 'download')
    if message.startswith('Deleted '):
        return LogEvent('info', 'delete', 'deleted')
    if message.startswith(('Deleting ', 'Removing ', 'Removed ', 'Quarantined ')):
        return LogEvent('info', 'delete')
    if message.startswith('Skipping '):
        action = '' if message.startswith(('Skipping auto-delete', 'Skipping orphan pruning')) else 'skipped'
        return LogEvent('info', 'skip', action)
    if message.startswith(('Skipped ', 'Keeping existing XMP sidecar ')):
        return LogEvent('info', 'skip')
    if message.endswith(' already exists'):
        return LogEvent('info', 'skip', 'skipped')

    # Untyped application/legacy messages still use the existing keyword categories.
    low = message.lower()
    if not prefix and any(k in low for k in ('error', 'exception', 'traceback', 'failed', '失败', '错误', 'timeout', '超时')):
        return LogEvent('error', 'error')
    if not prefix and any(k in low for k in ('warning', 'warn ', '警告', 'retry', '重试')):
        return LogEvent('warn', 'error')
    if (
        'have been downloaded' in low
        or 'processing manifest-owned files' in low
        or 'consecutive previously downloaded' in low
        or 'baseline rebuild' in low
        or 'rebuilding local auto-delete baseline' in low
    ):
        return LogEvent('info', 'system')
    if any(k in low for k in ('already exists', 'skipping', 'skipped', 'deduplicated', '跳过', '已存在', '未变化')):
        return LogEvent('info', 'skip')
    if any(k in low for k in ('deleting', 'deleted', 'removed', 'removing', 'cleanup', 'cleaned', '清理', '删除')):
        return LogEvent('info', 'delete')
    if any(k in low for k in ('downloading', 'downloaded', 'saved ', '下载', '已保存', '写入 xmp')):
        return LogEvent('info', 'download')
    if any(k in low for k in ('two-factor', 'authenticat', 'signing in', 'session', '2fa', '认证', '登录', '会话', '验证码')):
        return LogEvent('info', 'auth')
    return LogEvent('info', 'system')


def classify_log_line(text: str) -> tuple[str, str]:
    event = parse_log_event(text)
    return event.level, event.category


class RunLogStore:
    """Bounded per-run log storage sharing the Runner's lock and SQLite connection."""

    def __init__(self, db):
        self.db = db
        db.executescript("""
            CREATE TABLE IF NOT EXISTS run_logs(
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                run_id TEXT NOT NULL,
                at INTEGER NOT NULL,
                level TEXT NOT NULL,
                category TEXT NOT NULL,
                message TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS run_logs_run ON run_logs(run_id, seq);
            CREATE INDEX IF NOT EXISTS run_logs_at ON run_logs(at);
        """)
        self._counts: dict[str, dict[bool, tuple[int, int, bool]]] = {}

    def append(self, run_id: str, message: str, *, level: str | None = None,
               category: str | None = None, email: str | None = None, at: int | None = None,
               event: LogEvent | None = None) -> bool:
        clean = sanitize_log_line(message, email=email)
        if not clean:
            return False
        event = event or parse_log_event(clean)
        lvl = level if level in LEVELS else event.level
        cat = category if category in CATEGORIES else event.category
        cleanup = cat == 'delete'
        buckets = self._counts.setdefault(run_id, {})
        state = buckets.get(cleanup)
        marker = _CLEANUP_TRUNCATED if cleanup else _TRUNCATED
        if state is None:
            row = self.db.execute(
                """SELECT COUNT(*), COALESCE(SUM(LENGTH(CAST(message AS BLOB))),0), MAX(message=?)
                   FROM run_logs WHERE run_id=? AND (category='delete')=?""",
                (marker,run_id,cleanup),
            ).fetchone()
            state = buckets[cleanup] = (int(row[0]),int(row[1]),bool(row[2]))
        count, total_bytes, truncated = state
        if truncated:
            return False
        msg_bytes = len(clean.encode('utf-8'))
        ts = int(time.time()) if at is None else int(at)
        row_limit = CLEANUP_LOGS_PER_RUN if cleanup else MAX_LOGS_PER_RUN - CLEANUP_LOGS_PER_RUN
        byte_limit = CLEANUP_BYTES_PER_RUN if cleanup else MAX_BYTES_PER_RUN - CLEANUP_BYTES_PER_RUN
        if count >= row_limit or total_bytes + msg_bytes > byte_limit:
            self.db.execute(
                'INSERT INTO run_logs(run_id, at, level, category, message) VALUES(?,?,?,?,?)',
                (run_id, ts, 'warn', 'delete' if cleanup else 'system', marker),
            )
            buckets[cleanup] = (count + 1, total_bytes, True)
            return False
        self.db.execute(
            'INSERT INTO run_logs(run_id, at, level, category, message) VALUES(?,?,?,?,?)',
            (run_id, ts, lvl, cat, clean),
        )
        buckets[cleanup] = (count + 1, total_bytes + msg_bytes, False)
        return True

    def prune_old(
        self,
        keep_runs: int = RETAIN_RUNS,
        max_rows: int = MAX_TOTAL_ROWS,
        max_age_days: int | None = None,
        exclude_run_id: str | None = None,
    ) -> int:
        deleted = 0
        self.db.execute('BEGIN IMMEDIATE')
        try:
            if max_age_days is not None:
                cutoff = int(time.time()) - int(max_age_days) * 86400
                if exclude_run_id:
                    cur = self.db.execute(
                        'DELETE FROM run_logs WHERE at < ? AND run_id != ?',
                        (cutoff, exclude_run_id),
                    )
                else:
                    cur = self.db.execute('DELETE FROM run_logs WHERE at < ?', (cutoff,))
                deleted += int(cur.rowcount or 0)
                if cur.rowcount:
                    self._counts.clear()
            rows = self.db.execute(
                'SELECT run_id FROM run_logs GROUP BY run_id ORDER BY MAX(seq) DESC LIMIT -1 OFFSET ?',
                (keep_runs,),
            ).fetchall()
            for (old_id,) in rows:
                if exclude_run_id and old_id == exclude_run_id:
                    continue
                cur = self.db.execute('DELETE FROM run_logs WHERE run_id=?', (old_id,))
                deleted += int(cur.rowcount or 0)
                self._counts.pop(old_id, None)
            total = int(self.db.execute('SELECT COUNT(*) FROM run_logs').fetchone()[0])
            if total > max_rows:
                excess = total - max_rows
                if exclude_run_id:
                    cur = self.db.execute(
                        'DELETE FROM run_logs WHERE seq IN (SELECT seq FROM run_logs WHERE run_id != ? ORDER BY seq ASC LIMIT ?)',
                        (exclude_run_id, excess),
                    )
                else:
                    cur = self.db.execute(
                        'DELETE FROM run_logs WHERE seq IN (SELECT seq FROM run_logs ORDER BY seq ASC LIMIT ?)',
                        (excess,),
                    )
                deleted += int(cur.rowcount or 0)
                self._counts.clear()
            self.db.execute('COMMIT')
            return deleted
        except Exception:
            self.db.execute('ROLLBACK')
            raise

    def delete_run(self, run_id: str) -> int:
        cur = self.db.execute('DELETE FROM run_logs WHERE run_id=?', (run_id,))
        self._counts.pop(run_id, None)
        return int(cur.rowcount or 0)

    def clear(self) -> int:
        cur = self.db.execute('DELETE FROM run_logs')
        self._counts.clear()
        return int(cur.rowcount or 0)

    def read(self, run_id: str, *, category: str | None = None, after: int = 0, limit: int = 200) -> dict:
        if category is not None and category not in CATEGORIES:
            raise ValueError('invalid log category')
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError('invalid log cursor')
        sql = 'SELECT seq, run_id, at, level, category, message FROM run_logs WHERE run_id=? AND seq>?'
        args: list[object] = [run_id, after]
        if category is not None:
            sql += ' AND category=?'
            args.append(category)
        if after == 0:
            sql += ' ORDER BY seq DESC LIMIT ?'
            args.append(limit)
            rows = [dict(row) for row in self.db.execute(sql, args)]
            rows.reverse()
        else:
            sql += ' ORDER BY seq ASC LIMIT ?'
            args.append(limit)
            rows = [dict(row) for row in self.db.execute(sql, args)]
        counts = {k: 0 for k in ('download', 'skip', 'delete', 'auth', 'error', 'system')}
        truncated = False
        for cat, cnt in self.db.execute(
            'SELECT category, COUNT(*) FROM run_logs WHERE run_id=? GROUP BY category', (run_id,)
        ):
            if cat in counts:
                counts[cat] = int(cnt)
        if self.db.execute(
            'SELECT 1 FROM run_logs WHERE run_id=? AND message IN (?,?) LIMIT 1',
            (run_id,_TRUNCATED,_CLEANUP_TRUNCATED),
        ).fetchone():
            truncated = True
        return {
            'rows': rows,
            'cursor': rows[-1]['seq'] if rows else after,
            'truncated': truncated,
            'counts': counts,
        }

    def iter_export(self, run_id: str, fmt: str = 'text'):
        if fmt not in ('text', 'jsonl'):
            raise ValueError('invalid export format')
        after = 0
        while True:
            rows = [dict(r) for r in self.db.execute(
                'SELECT seq, run_id, at, level, category, message FROM run_logs '
                'WHERE run_id=? AND seq>? ORDER BY seq ASC LIMIT 200',
                (run_id, after),
            )]
            if not rows:
                return
            if fmt == 'jsonl':
                yield ''.join(json.dumps(r, ensure_ascii=False) + '\n' for r in rows)
            else:
                lines = []
                for r in rows:
                    ts = time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime(r['at']))
                    lines.append(f"[{ts}Z] [{r['level'].upper()}] [{r['category']}] {r['message']}\n")
                yield ''.join(lines)
            after = rows[-1]['seq']

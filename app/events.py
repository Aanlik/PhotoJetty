"""Bounded structured events. Never accept log text, exception text or engine fields."""
import json
import time

TERMINAL = frozenset({
    'completed','failed','launch_failed','event_write_failed','cancelled','timeout','interrupted','storage_lost',
    'needs_auth','unknown','network','limited','service','empty','incomplete','pending_verification','cleanup_pending',
})
PHASES = frozenset({
    'auth_exited','session_valid','sample_exited','backup_exited',
    'xmp_only_exited','list_names_exited','rebuild_baseline_exited',
    'engine_nonzero','stream_exhausted',
    'await_password','await_code',
})


class EventLog:
    """The Runner serializes access using its own lock and SQLite connection."""

    def __init__(self, db):
        self.db = db
        db.executescript("""
            CREATE TABLE IF NOT EXISTS run_events(
                seq INTEGER PRIMARY KEY AUTOINCREMENT, run_id TEXT NOT NULL,
                account_id TEXT NOT NULL, action TEXT NOT NULL, at INTEGER NOT NULL,
                code TEXT NOT NULL, files INTEGER);
            CREATE INDEX IF NOT EXISTS events_run ON run_events(run_id,seq);
            CREATE INDEX IF NOT EXISTS events_account ON run_events(account_id,seq);
            CREATE TRIGGER IF NOT EXISTS run_terminal_event
            AFTER UPDATE OF stage ON runs
            WHEN OLD.stage='running' AND NEW.stage!='running'
            BEGIN
                INSERT INTO run_events(run_id,account_id,action,at,code,files)
                SELECT NEW.id,account_id,NEW.action,CAST(strftime('%s','now') AS INTEGER),
                       NEW.stage,NEW.files FROM run_events
                WHERE run_id=NEW.id AND code='running' LIMIT 1;
            END;
        """)

        # Historical events have no claim. Never expose it through read/export.
        if not any(row[1]=='schedule_claim' for row in db.execute('PRAGMA table_info(run_events)')):
            db.execute('ALTER TABLE run_events ADD COLUMN schedule_claim TEXT')
        if not any(row[1]=='task_id' for row in db.execute('PRAGMA table_info(run_events)')):
            db.execute('ALTER TABLE run_events ADD COLUMN task_id TEXT')
        db.execute("""CREATE INDEX IF NOT EXISTS task_open
                      ON run_events(task_id,account_id,seq) WHERE code='running'""")
        db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS scheduled_open
                      ON run_events(schedule_claim) WHERE schedule_claim IS NOT NULL""")

    def start(self, job, account_id, *, claim=None):
        now = int(time.time())
        self.db.execute('SAVEPOINT start_run')
        try:
            task_id=job.task_id
            if claim is None and job.action=='backup' and task_id is not None:
                # Check under the same savepoint as the opening event. A stale
                # admin page must not replay an unresolved scheduled backup.
                if self.db.execute("""SELECT 1 FROM schedule_state
                                      WHERE task_id=? AND claim IS NOT NULL""",(task_id,)).fetchone():
                    raise BlockingIOError
            if claim is not None:
                # Fence stale launchers before any worker starts. The binding,
                # run and opening event either all commit or all roll back.
                if job.action != 'backup' or not claim.startswith('reserved:'):
                    raise BlockingIOError
                bound = self.db.execute("""
                    UPDATE schedule_state SET run_id=?
                    WHERE claim=? AND account_id=? AND run_id IS NULL AND resumed_at IS NULL
                    AND NOT EXISTS (SELECT 1 FROM schedule_pause WHERE account_id=?)
                    AND NOT EXISTS (SELECT 1 FROM schedule_manual_pause WHERE task_id=schedule_state.task_id)
                """,(job.id,claim,account_id,account_id))
                if bound.rowcount != 1:
                    raise BlockingIOError
                task_id=self.db.execute('SELECT task_id FROM schedule_state WHERE claim=?',(claim,)).fetchone()[0]
            self.db.execute("INSERT INTO runs(id, action, started, stage, files) VALUES(?,?,?,'running',NULL)",
                            (job.id,job.action,now))
            self.db.execute("""INSERT INTO run_events(run_id,account_id,action,at,code,schedule_claim,task_id)
                               VALUES(?,?,?,?,'running',?,?)""",(job.id,account_id,job.action,now,claim,task_id))
        except BaseException:
            self.db.execute('ROLLBACK TO start_run')
            raise
        finally:
            self.db.execute('RELEASE start_run')

    def phase(self, job, code):
        if code not in PHASES:
            raise ValueError('invalid event type')
        self.db.execute("""
            INSERT INTO run_events(run_id,account_id,action,at,code)
            SELECT run_id,account_id,action,?,? FROM run_events
            WHERE run_id=? AND code='running' LIMIT 1
        """,(int(time.time()),code,job.id))

    def read(self, *, run_id=None, account_id=None, after=0, limit=100, through=None,
             task_id=None, since=None, until=None, result=None, latest=False, before=None):
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 200:
            raise ValueError('invalid event page')
        sql = 'SELECT seq,run_id,account_id,action,at,code,files FROM run_events WHERE seq>?'
        args = [after]
        if through is not None:
            sql += ' AND seq<=?'
            args.append(through)
        if run_id is not None:
            sql += ' AND run_id=?'
            args.append(run_id)
        if account_id is not None:
            sql += ' AND account_id=?'
            args.append(account_id)
        if task_id is not None:
            sql += " AND run_id IN (SELECT run_id FROM run_events WHERE code='running' AND task_id=?)"
            args.append(task_id)
        # Filter immutable events, not mutable runs: a later completion must
        # never make earlier events appear behind an acknowledged cursor.
        if result is not None:
            sql += ' AND code=?'
            args.append(result)
        if since is not None:
            sql += ' AND at>=?'
            args.append(since)
        if until is not None:
            sql += ' AND at<?'
            args.append(until)
        if before is not None:
            sql += ' AND seq<?'
            args.append(before)
        rows = []
        order=' ORDER BY seq DESC LIMIT ?' if latest else ' ORDER BY seq LIMIT ?'
        for item in self.db.execute(sql+order,[*args,limit+int(latest)]):
            row = dict(item)
            count = row['files']
            row['count_text'] = f'新增 {count} 个文件' if count is not None else '未统计'
            rows.append(row)
        return rows[::-1] if latest else rows

    @staticmethod
    def encode(rows):
        """JSONL page, continued using the last seq. No raw lines or account IDs."""
        columns = ('seq','run_id','action','at','code','files','count_text')
        return ''.join(json.dumps({k:row[k] for k in columns},ensure_ascii=False) + '\n'
                       for row in rows)

    def export_page(self, **filters):
        return self.encode(self.read(**filters))

    def _protected_run_ids(self):
        rows = self.db.execute("""
            SELECT id FROM runs WHERE stage='running'
            UNION
            SELECT run_id FROM schedule_state WHERE claim IS NOT NULL AND run_id IS NOT NULL
        """).fetchall()
        return {r[0] for r in rows if r[0]}

    def clear(self, run_id=None):
        """Remove finished run summaries and events, never touching active/pending-claim runs."""
        self.db.execute('BEGIN IMMEDIATE')
        try:
            protected = self._protected_run_ids()
            if run_id is not None:
                if run_id in protected:
                    self.db.execute('COMMIT')
                    return 0
                cur = self.db.execute('DELETE FROM run_events WHERE run_id=?', (run_id,))
                self.db.execute('DELETE FROM runs WHERE id=?', (run_id,))
                self.db.execute('COMMIT')
                return int(cur.rowcount or 0)
            if protected:
                marks = ','.join('?' for _ in protected)
                args = tuple(protected)
                cur = self.db.execute(f'DELETE FROM run_events WHERE run_id NOT IN ({marks})', args)
                self.db.execute(f'DELETE FROM runs WHERE id NOT IN ({marks})', args)
            else:
                cur = self.db.execute('DELETE FROM run_events')
                self.db.execute('DELETE FROM runs')
            self.db.execute('COMMIT')
            return int(cur.rowcount or 0)
        except Exception:
            self.db.execute('ROLLBACK')
            raise

    def prune_old(self, keep_runs=100, max_age_days=None):
        """Keep at most keep_runs finished runs and optionally drop runs older than max_age_days."""
        import time
        self.db.execute('BEGIN IMMEDIATE')
        try:
            protected = self._protected_run_ids()
            to_delete = set()
            if max_age_days is not None:
                cutoff = int(time.time()) - int(max_age_days) * 86400
                old_by_age = self.db.execute(
                    "SELECT id FROM runs WHERE stage!='running' AND started < ?",
                    (cutoff,),
                ).fetchall()
                to_delete.update(r[0] for r in old_by_age if r[0])
            rows = self.db.execute(
                "SELECT id FROM runs WHERE stage!='running' ORDER BY rowid DESC LIMIT -1 OFFSET ?",
                (keep_runs,),
            ).fetchall()
            to_delete.update(r[0] for r in rows if r[0])
            deleted = 0
            for old_id in to_delete:
                if old_id in protected:
                    continue
                cur = self.db.execute('DELETE FROM run_events WHERE run_id=?', (old_id,))
                self.db.execute('DELETE FROM runs WHERE id=?', (old_id,))
                deleted += int(cur.rowcount or 0)
            self.db.execute('COMMIT')
            return deleted
        except Exception:
            self.db.execute('ROLLBACK')
            raise

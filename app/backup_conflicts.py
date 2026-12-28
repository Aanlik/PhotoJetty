"""Durable observations. A decision here never grants permission to change a file."""
import json


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS backup_conflict(
        id INTEGER PRIMARY KEY, task TEXT NOT NULL, account TEXT NOT NULL,
        destination TEXT NOT NULL, observation TEXT NOT NULL, last_run TEXT NOT NULL,
        keep INTEGER NOT NULL DEFAULT 0, UNIQUE(task,account,destination,observation))""")


def destination(task):
    return json.dumps([task.archive_root, task.folder, getattr(task.advanced, 'library', None)])


def observe(db, task_id, task, run_id, observations):
    for observation in observations:
        db.execute("""INSERT INTO backup_conflict(task,account,destination,observation,last_run)
                   VALUES(?,?,?,?,?) ON CONFLICT(task,account,destination,observation)
                   DO UPDATE SET last_run=excluded.last_run""",
                   (task_id, task.identity, destination(task), json.dumps(observation, sort_keys=True), run_id))


def records(db, task_id, task):
    return [dict(id=row[0], run=row[1], keep=bool(row[2]), **json.loads(row[3]))
            for row in db.execute("""SELECT id,last_run,keep,observation FROM backup_conflict
               WHERE task=? AND account=? AND destination=? ORDER BY keep,id DESC""",
               (task_id,task.identity,destination(task)))]


def decide(db, task_id, task, key, run, keep):
    return db.execute("""UPDATE backup_conflict SET keep=? WHERE id=? AND last_run=? AND task=?
                        AND account=? AND destination=?""",
                      (keep,key,run,task_id,task.identity,destination(task))).rowcount == 1

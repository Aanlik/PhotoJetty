"""Durable observations and revocable, next-backup-only repair decisions."""
import json
import time
from pathlib import Path


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS backup_conflict(
        id INTEGER PRIMARY KEY, task TEXT NOT NULL, account TEXT NOT NULL,
        destination TEXT NOT NULL, observation TEXT NOT NULL, last_run TEXT NOT NULL,
        keep INTEGER NOT NULL DEFAULT 0, UNIQUE(task,account,destination,observation))""")
    setup_inventory(db)


def destination(task):
    return json.dumps([task.archive_root, task.folder, getattr(task.advanced, 'library', None)])


def observe(db, task_id, task, run_id, observations):
    for observation in observations:
        db.execute("""INSERT INTO backup_conflict(task,account,destination,observation,last_run)
                   VALUES(?,?,?,?,?) ON CONFLICT(task,account,destination,observation)
                   DO UPDATE SET last_run=excluded.last_run""",
                   (task_id, task.identity, destination(task), json.dumps(observation, sort_keys=True), run_id))


HISTORY = "archived=0 AND decision IN ('changed','verified','saved')"
QUEUED = "archived=0 AND decision='verify'"
VISIBLE = "archived=0 AND grouped!=1 AND decision NOT IN ('changed','verified','saved','verify')"
RECOVERY_ROW = """archived=0 AND decision='interrupted'
    AND COALESCE(json_extract(observation,'$.reason'),'') IN ('cleanup_recovery','cleanup')"""
RECOVERY = f"""({RECOVERY_ROW}) AND NOT (json_extract(observation,'$.reason')='cleanup'
    AND EXISTS (SELECT 1 FROM backup_conflict AS batch WHERE batch.archived=0
    AND batch.decision='interrupted' AND json_extract(batch.observation,'$.reason')='cleanup_recovery'
    AND (batch.task,batch.account,batch.destination,batch.last_run)=
        (backup_conflict.task,backup_conflict.account,backup_conflict.destination,backup_conflict.last_run)
    AND json_extract(batch.observation,'$.ticket_id')=backup_conflict.id))"""
TASK_VISIBLE = f"{VISIBLE} AND NOT ({RECOVERY_ROW})"
IMPORTS = "grouped=1 AND archived=0 AND decision='open'"
# These exact archived states come from hiding a same-size, unverified observation.
# Completed outcomes and acknowledged recovery tickets are never restorable.
HIDDEN = """archived=1 AND json_extract(observation,'$.reason')='unverified'
    AND ((grouped=1 AND decision='open') OR (grouped=0 AND decision='keep'
    AND json_extract(observation,'$.actual')>0
    AND json_extract(observation,'$.actual')=json_extract(observation,'$.expected')))"""
RECORD_FIELDS = ('asset','version','path','expected','actual','reason','component','can_save','xmp',
                 'copy_path','detail','rule','recovery_paths','interrupted_state','cleanup_outcome')


def count_view(db, task_id, task, visibility):
    return db.execute(f"""SELECT count(*) FROM backup_conflict WHERE {visibility}
                      AND task=? AND account=? AND destination=?""",
                      (task_id,task.identity,destination(task))).fetchone()[0]


def clear_history(db, *, scope=None, run=None, exclude=()):
    query = "UPDATE backup_conflict SET archived=1 WHERE archived=0 AND decision IN ('changed','verified','saved')"
    args = []
    if scope is not None:
        query += ' AND (task,account,destination)=(?,?,?)'
        args.extend(scope)
    if run is not None:
        query += ' AND last_run=?'
        args.append(run)
    if exclude:
        query += ' AND last_run NOT IN (SELECT value FROM json_each(?))'
        args.append(json.dumps(list(exclude)))
    return db.execute(query,args).rowcount


def prune_history(db, max_age_days, *, active_run=None, exclude=()):
    cutoff = int(time.time()) - max_age_days * 86400
    expired = """finished_at < ? AND last_run IS NOT ? AND decision IN ('changed','verified','saved')"""
    args = (cutoff, active_run)
    if exclude:
        expired += " AND last_run NOT IN (SELECT value FROM json_each(?))"
        args += (json.dumps(list(exclude)),)
    with db:
        db.execute('BEGIN IMMEDIATE')
        # A completed destructive operation remains spent after its display log expires.
        db.execute(f"""INSERT OR IGNORE INTO cleanup_completed_gate
            SELECT task,account,destination,json_extract(observation,'$.gate') FROM backup_conflict
            WHERE {expired} AND decision='verified' AND json_extract(observation,'$.gate') IS NOT NULL""", args)
        db.execute(f"UPDATE backup_conflict SET archived=1 WHERE {expired} AND archived=0", args)
        # Keep the row-ID high water mark: IDs also name previously saved copies.
        return db.execute(f"""DELETE FROM backup_conflict WHERE {expired}
            AND id < (SELECT max(id) FROM backup_conflict)""",args).rowcount


def count(db, task_id, task):
    return count_view(db, task_id, task, VISIBLE)


def run_count(db, run):
    return db.execute(f"SELECT count(*) FROM backup_conflict WHERE last_run=? AND {VISIBLE}",
                      (run,)).fetchone()[0]


def pending_imports(db, task_id, task):
    return count_view(db, task_id, task, IMPORTS)


def dismiss_imports(db, scope, through):
    """Dismiss only existing observations, never future rows or execution decisions."""
    return db.execute("""UPDATE backup_conflict SET archived=1 WHERE grouped=1 AND archived=0
        AND decision='open' AND (task,account,destination)=(?,?,?) AND id<=?""",
        (*scope,through)).rowcount


def task_settings(task):
    return json.dumps(task.model_dump(exclude={'display_name'}), sort_keys=True)


def revoke_cleanup_approvals(db, task_id):
    """Settings changes revoke queued grants, including grants for older destinations."""
    db.execute("DELETE FROM cleanup_baseline WHERE task=?", (task_id,))
    return db.execute("""UPDATE backup_conflict SET decision='open', keep=0, claim=NULL, approval_stamp=NULL
                         WHERE task=? AND decision IN ('retry','allow_delete')""",(task_id,)).rowcount


LOCAL_DELETE = '同步删除本地文件'
CLOUD_RETRY_RULES = {'下载后删除云端原件','按天数清理云端','按清单删除'}
ISOLATION_RETRY_RULES = {'隔离孤立文件','隔离未认领文件'}


def retry_eligible(observation, settings):
    return bool(observation.get("can_retry")) and observation.get("cleanup_settings") == settings


def single_retry_eligible(observation, settings):
    rule = observation.get('rule')
    if rule not in ISOLATION_RETRY_RULES | CLOUD_RETRY_RULES:
        return False
    gate = cleanup_gate(observation,settings)
    return gate is not None and (rule in ISOLATION_RETRY_RULES or
                                 all(isinstance(v,str) and v for v in gate[1:3]))


def cleanup_gate(observation, settings):
    if (observation.get('reason') != 'cleanup'
            or not retry_eligible(observation, settings)
            or not isinstance(observation.get('path'),str) or not observation['path']):
        return None
    try:
        gate = json.loads(observation.get('gate'))
    except (TypeError, ValueError):
        return None
    if (not isinstance(gate,list) or len(gate) != 8
            or gate[:4] != [observation.get(k) for k in ('rule','asset','version','path')]
            or gate[6] != settings):
        return None
    return gate


def local_delete_gate(observation, settings):
    gate = cleanup_gate(observation,settings)
    if (gate is None or gate[0]!=LOCAL_DELETE or gate[7] is not None
            or not all(isinstance(v,str) and v for v in gate[1:3]) or not Path(gate[3]).is_absolute()):
        return None
    return gate


def local_original_stamps(db, scope, gate):
    _, asset, version, path, zone, volume, *_ = gate
    rows = db.execute("""SELECT resource, stamp FROM inventory_reference WHERE (task,account,destination)=(?,?,?)
        AND path=? AND verified=1 AND json_extract(resource,'$.asset')=?
        AND json_extract(resource,'$.version')=?""", (*scope,path,asset,version))
    for raw, proof in rows:
        ref = json.loads(raw)
        if (ref.get('zone')==zone and ref.get('volume')==volume and ref.get('master')
                and ref.get('resource') and ref.get('component')=='AssetVersionSize:original'):
            yield proof


def local_delete_stamp(db, scope, gate):
    """Bind the approval to an already verified original at the exact displayed path."""
    from icloudpd.photojetty_inventory import encode, stamp

    path = Path(gate[3])
    try:
        proof = stamp(path)
        if not proof or path.parent.resolve() != path.parent:
            return None
    except (OSError, RuntimeError):
        return None
    encoded = encode(proof)
    return encoded if encoded in local_original_stamps(db, scope, gate) else None


def verification_eligible(observation, settings):
    return (observation.get('reason')=='unverified' and observation.get('stamp')
            and all(observation.get(k) for k in ('zone','asset','master','version','resource'))
            and bool(observation.get('actual')) and observation['actual']==observation.get('expected')
            and observation.get('settings')==settings)


def verification_candidates(db, scope, settings, through=2**63-1):
    return [key for key,raw in db.execute("""SELECT id,observation FROM backup_conflict
        WHERE (task,account,destination)=(?,?,?) AND archived=0 AND id<=?
        AND (decision='open' OR decision='mismatch'
            AND json_extract(observation,'$.component') LIKE 'LivePhotoVersionSize:%'
            AND lower(json_extract(observation,'$.path')) LIKE '%.mov')
        AND json_extract(observation,'$.reason')='unverified'
        ORDER BY id""",(*scope,through)) if verification_eligible(json.loads(raw),settings)]


def queue_verification(db, scope, ids, active_run):
    db.executemany("""UPDATE backup_conflict SET decision='verify',keep=0,grouped=0,
        excluded_run=COALESCE(?,(SELECT run FROM inventory_scan WHERE task=? AND state='scanning'
        ORDER BY rowid DESC LIMIT 1))
        WHERE id=?""",((active_run,scope[0],key) for key in ids))


def records(db, task_id, task, before=None, limit=21, *, imports=False, history=False, queued=False,
            exclude_recovery=False):
    scope=(task_id,task.identity,destination(task))
    visibility=IMPORTS if imports else HISTORY if history else QUEUED if queued else TASK_VISIBLE if exclude_recovery else VISIBLE
    rows=db.execute(f"""SELECT id,last_run,keep,observation,decision,grouped,retry_revoked,action_revision,blocked_copy,cleanup_outcome FROM backup_conflict
               WHERE {visibility} AND task=? AND account=? AND destination=? AND id<? ORDER BY id DESC LIMIT ?""",
               (*scope,before if before is not None else 2**63-1,limit))
    settings = task_settings(task)
    return [describe_record(db, scope, settings, row, imports=imports) for row in rows]


def describe_record(db, scope, settings, row, *, imports=False):
    key,run,keep,raw,decision,grouped,revoked,revision,blocked_copy,outcome=row
    obs=json.loads(raw)
    gate=local_delete_gate(obs,settings) if decision=='open' else None
    if blocked_copy and decision=='interrupted':
        obs['copy_path']=blocked_copy
        obs['interrupted_state']='copy_occupied'
    if outcome:
        obs['cleanup_outcome']=outcome
    if decision=='saved':
        source=Path(obs['path'])
        obs['copy_path']=str(source.with_name(f'PJ-copy-{key}{source.suffix}'))
    return dict(can_verify=decision in ('open','keep','mismatch') and verification_eligible(obs,settings),
                can_dismiss=(imports or (decision=="keep" and grouped==0 and obs.get("reason")=="unverified"
                                        and bool(obs.get("actual")) and obs.get("actual")==obs.get("expected"))),
                id=key,run=run,revision=revision,keep=bool(keep),decision=decision,
                can_retry=decision=='open' and single_retry_eligible(obs,settings),
                retry_revoked=decision=='open' and bool(revoked),
                can_allow_delete=gate is not None and any(local_original_stamps(db,scope,gate)),
                stale_cleanup=decision=='open' and bool(obs.get('can_retry')) and not retry_eligible(obs,settings),
                **{k:obs[k] for k in RECORD_FIELDS if k in obs})

def recovery_revision(db):
    return db.execute("SELECT revision FROM cleanup_recovery_revision WHERE id=1").fetchone()[0]


def recovery_count(db):
    return db.execute(f"SELECT count(*) FROM backup_conflict WHERE {RECOVERY}").fetchone()[0]


def recovery_records(db, before=None, limit=21):
    rows = db.execute(f"""SELECT id,last_run,task,destination,observation,action_revision FROM backup_conflict
        WHERE {RECOVERY} AND id<? ORDER BY id DESC LIMIT ?""",
        (before if before is not None else 2**63-1, limit))
    result = []
    for key, run, task_id, raw_destination, raw_observation, revision in rows:
        root, folder, library = json.loads(raw_destination)
        obs = json.loads(raw_observation)
        result.append(dict(id=key,run=run,revision=revision,decision='interrupted',task_id=task_id,
                           archive_root=root,folder=folder,library=library,
                           **{k:obs[k] for k in RECORD_FIELDS if k in obs}))
    return result


def decide(db, task_id, task, key, run, keep):
    return select_action(db,task_id,task,key,run,"keep" if keep else "open")


def setup_inventory(db):
    columns = {r[1] for r in db.execute("PRAGMA table_info(backup_conflict)")}
    if 'decision' not in columns:
        db.execute("ALTER TABLE backup_conflict ADD COLUMN decision TEXT NOT NULL DEFAULT 'open'")
        db.execute("UPDATE backup_conflict SET decision='keep' WHERE keep=1")
    if 'grouped' not in columns:
        db.execute('ALTER TABLE backup_conflict ADD COLUMN grouped INTEGER NOT NULL DEFAULT 0')
    if 'archived' not in columns:
        db.execute('ALTER TABLE backup_conflict ADD COLUMN archived INTEGER NOT NULL DEFAULT 0')
    if 'claim' not in columns:
        db.execute("ALTER TABLE backup_conflict ADD COLUMN claim TEXT")
    if 'excluded_run' not in columns:
        db.execute("ALTER TABLE backup_conflict ADD COLUMN excluded_run TEXT")
    if 'approval_stamp' not in columns:
        db.execute('ALTER TABLE backup_conflict ADD COLUMN approval_stamp TEXT')
    if 'retry_revoked' not in columns:
        db.execute('ALTER TABLE backup_conflict ADD COLUMN retry_revoked INTEGER NOT NULL DEFAULT 0')
    for name, kind in (('action_revision','INTEGER NOT NULL DEFAULT 0'),
                       ('blocked_copy','TEXT'),('cleanup_outcome','TEXT')):
        if name not in columns:
            db.execute(f'ALTER TABLE backup_conflict ADD COLUMN {name} {kind}')
    db.executescript("""
        CREATE TABLE IF NOT EXISTS cleanup_recovery_revision(id INTEGER PRIMARY KEY, revision INTEGER NOT NULL);
        INSERT OR IGNORE INTO cleanup_recovery_revision VALUES(1,0);
        CREATE TRIGGER IF NOT EXISTS conflict_action_revision AFTER UPDATE ON backup_conflict
        WHEN NEW.last_run IS NOT OLD.last_run OR NEW.decision IS NOT OLD.decision
          OR NEW.observation IS NOT OLD.observation OR NEW.archived IS NOT OLD.archived
          OR NEW.approval_stamp IS NOT OLD.approval_stamp OR NEW.grouped IS NOT OLD.grouped
          OR NEW.blocked_copy IS NOT OLD.blocked_copy OR NEW.cleanup_outcome IS NOT OLD.cleanup_outcome
        BEGIN
          UPDATE backup_conflict SET action_revision=OLD.action_revision+1 WHERE id=NEW.id;
        END;
    """)
    for event, rows in (('INSERT', ('NEW',)), ('UPDATE', ('OLD','NEW')), ('DELETE', ('OLD',))):
        predicate = ' OR '.join(
            f"({r}.archived=0 AND {r}.decision='interrupted' AND "
            f"json_extract({r}.observation,'$.reason') IN ('cleanup','cleanup_recovery'))" for r in rows)
        if event=='UPDATE':
            predicate = (f"({predicate}) AND (OLD.last_run IS NOT NEW.last_run "
                         "OR OLD.decision IS NOT NEW.decision OR OLD.archived IS NOT NEW.archived "
                         "OR OLD.observation IS NOT NEW.observation)")
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS recovery_revision_{event.lower()}
            AFTER {event} ON backup_conflict WHEN {predicate} BEGIN
              UPDATE cleanup_recovery_revision SET revision=revision+1 WHERE id=1;
            END""")
    if 'finished_at' not in columns:
        db.execute("ALTER TABLE backup_conflict ADD COLUMN finished_at INTEGER")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runs'").fetchone():
            db.execute("""UPDATE backup_conflict SET finished_at=(
                SELECT started FROM runs WHERE id=backup_conflict.last_run)
                WHERE decision IN ('changed','verified','saved')""")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS cleanup_completed_gate(
            task TEXT, account TEXT, destination TEXT, gate TEXT,
            PRIMARY KEY(task,account,destination,gate));
        CREATE INDEX IF NOT EXISTS conflict_finished ON backup_conflict(finished_at) WHERE finished_at IS NOT NULL;
        CREATE TRIGGER IF NOT EXISTS conflict_finish_clock AFTER UPDATE OF decision ON backup_conflict
        WHEN NEW.decision != OLD.decision
        BEGIN
            UPDATE backup_conflict SET finished_at=CASE WHEN NEW.decision IN ('changed','verified','saved')
                THEN unixepoch() ELSE NULL END WHERE id=NEW.id;
        END;
        UPDATE backup_conflict SET finished_at=unixepoch()
        WHERE finished_at IS NULL AND decision IN ('changed','verified','saved');
        CREATE TABLE IF NOT EXISTS cleanup_baseline(task TEXT PRIMARY KEY, run TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS cleanup_absence(identity TEXT PRIMARY KEY, run TEXT);
        CREATE TABLE IF NOT EXISTS cleanup_request(identity TEXT PRIMARY KEY, state TEXT);
        CREATE TABLE IF NOT EXISTS inventory_scan(
            run TEXT PRIMARY KEY, task TEXT, account TEXT, destination TEXT, settings TEXT,
            state TEXT NOT NULL DEFAULT 'interrupted', full_scan INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS inventory_asset(
            run TEXT, zone TEXT, asset TEXT, master TEXT, revision TEXT,
            PRIMARY KEY(run,zone,asset));
        CREATE TABLE IF NOT EXISTS inventory_local(
            path TEXT, stamp TEXT, source TEXT NOT NULL, PRIMARY KEY(path,stamp));
        CREATE TABLE IF NOT EXISTS inventory_reference(
            task TEXT, account TEXT, destination TEXT, resource TEXT, path TEXT, stamp TEXT,
            verified INTEGER NOT NULL, last_run TEXT,
            PRIMARY KEY(task,account,destination,resource,path));
        CREATE TABLE IF NOT EXISTS inventory_mov_equivalence(
            task TEXT, account TEXT, destination TEXT, resource TEXT, path TEXT, stamp TEXT,
            PRIMARY KEY(task,account,destination,resource,path));
        CREATE INDEX IF NOT EXISTS conflict_by_run ON backup_conflict(last_run) WHERE grouped!=1;
        CREATE INDEX IF NOT EXISTS conflict_group ON backup_conflict(task,account,destination,grouped,decision);
        CREATE INDEX IF NOT EXISTS grouped_path ON backup_conflict(json_extract(observation,'$.path')) WHERE grouped=1;
        CREATE INDEX IF NOT EXISTS conflict_hidden_kept_path ON backup_conflict(json_extract(observation,'$.path'))
            WHERE grouped=0 AND decision='keep' AND archived=1;
        CREATE INDEX IF NOT EXISTS conflict_page ON backup_conflict(task,account,destination,id);
        CREATE INDEX IF NOT EXISTS conflict_component ON backup_conflict(
            task,account,destination,json_extract(observation,'$.asset'),json_extract(observation,'$.component'));
        CREATE INDEX IF NOT EXISTS inventory_ref_path ON inventory_reference(path);
    """)
    db.execute("CREATE INDEX IF NOT EXISTS ref_asset_scope ON inventory_reference(task,account,destination,json_extract(resource,'$.asset'))")
    db.execute("CREATE INDEX IF NOT EXISTS ref_inode ON inventory_reference(json_extract(stamp,'$[0]'),json_extract(stamp,'$[1]'))")
    db.execute("CREATE INDEX IF NOT EXISTS conflict_gate ON backup_conflict(task,account,destination,json_extract(observation,'$.gate'))")
    db.execute(f"CREATE INDEX IF NOT EXISTS conflict_recovery ON backup_conflict(id) WHERE {RECOVERY_ROW}")
    scan_columns={r[1] for r in db.execute("PRAGMA table_info(inventory_scan)")}
    if 'zone' not in scan_columns:
        db.execute("ALTER TABLE inventory_scan ADD COLUMN zone TEXT")
    if 'membership_retained' not in scan_columns:
        db.execute("ALTER TABLE inventory_scan ADD COLUMN membership_retained INTEGER NOT NULL DEFAULT 1")
    db.execute("UPDATE inventory_scan SET state='interrupted' WHERE state='scanning'")
    db.execute("UPDATE backup_conflict SET decision='interrupted',claim=NULL WHERE decision='running'")
    db.execute("""UPDATE backup_conflict SET archived=0
        WHERE archived=1 AND grouped=0 AND decision IN ('open','interrupted')
          AND json_extract(observation,'$.can_save')=1""")
    # Older clients could queue a local delete through the generic retry path.
    # Retain its evidence and make the revoked choice visible; never migrate it into a grant.
    db.execute("""UPDATE backup_conflict SET decision='open',archived=0,keep=0,
        approval_stamp=NULL,claim=NULL,excluded_run=NULL,retry_revoked=1
        WHERE decision='retry' AND json_extract(observation,'$.reason')='cleanup'
        AND json_extract(observation,'$.rule')=?""",(LOCAL_DELETE,))
    # Older releases stored run-wide notices as actionable rows. Archive only
    # those exact notices, never file-level records or spent gates.
    db.execute("""UPDATE backup_conflict SET archived=1, decision='changed', claim=NULL
        WHERE archived=0 AND decision IN ('open','keep','retry')
        AND json_extract(observation,'$.reason')='cleanup'
        AND json_type(observation,'$.asset')='null' AND json_type(observation,'$.version')='null'
        AND (json_extract(observation,'$.rule'), json_extract(observation,'$.detail')) IN (
            ('清理范围','本轮清单不足以验证清理范围'),
            ('清理检查','无法核实清单、文件或挂载状态'),
            ('同步删除本地文件','未取得所需图库的完整清单，本轮不判断本地文件已失去引用'),
            ('隔离孤立文件','未取得所需图库的完整清单，本轮不判断本地文件已失去引用')
        )""")


def _prune_incomplete_members(db, run):
    # A conflict owns its evidence in backup_conflict, not in the per-run member list.
    # Keep the newest attempt and the last complete baseline, never every failed night.
    stale = """SELECT old.run FROM inventory_scan old JOIN inventory_scan new ON
        (old.task,old.account,old.destination)=(new.task,new.account,new.destination)
        WHERE new.run=? AND old.rowid<new.rowid AND old.full_scan=0 AND old.membership_retained=1"""
    db.execute('DELETE FROM inventory_asset WHERE run IN (' + stale + ')',(run,))
    db.execute('UPDATE inventory_scan SET membership_retained=0 WHERE run IN (' + stale + ')',(run,))


def begin_scan(db, task_id, task, run):
    settings = task_settings(task)
    db.execute("""INSERT INTO inventory_scan(run,task,account,destination,settings,state)
               VALUES(?,?,?,?,?,'scanning')""", (run,task_id,task.identity,destination(task),settings))
    _prune_incomplete_members(db, run)
    return settings


def finish_scan(db, run, status, full_scan):
    db.execute("UPDATE inventory_scan SET state=?,full_scan=? WHERE run=?", (status,full_scan,run))
    _prune_incomplete_members(db, run)
    if full_scan:
        # Keep the newest complete membership set per task/account/destination/configuration.
        # Incomplete and partial scans never replace a complete membership set.
        db.execute("""DELETE FROM inventory_asset WHERE run IN (
            SELECT old.run FROM inventory_scan old JOIN inventory_scan new ON
              (old.task,old.account,old.destination,old.settings,old.zone)=(new.task,new.account,new.destination,new.settings,new.zone)
            WHERE new.run=? AND old.run!=new.run AND old.full_scan=1 AND old.membership_retained=1)""",(run,))
        db.execute("""UPDATE inventory_scan SET membership_retained=0
            WHERE full_scan=1 AND membership_retained=1 AND run!=? AND (task,account,destination,settings,zone)=
            (SELECT task,account,destination,settings,zone FROM inventory_scan WHERE run=?)""",(run,run))
    db.execute("""UPDATE backup_conflict SET decision='interrupted', claim=NULL
               WHERE claim=? AND decision='running'""", (run,))


def acknowledge_recovery(db, key, run, *, scope=None, revision=None):
    def apply():
        row = db.execute(f"""UPDATE backup_conflict
            SET archived=1,decision='changed',claim=NULL,approval_stamp=NULL
            WHERE {RECOVERY} AND id=? AND last_run=? AND (? IS NULL OR action_revision=?)"""
            + (" AND (task,account,destination)=(?,?,?)" if scope is not None else "")
            + """ RETURNING task,account,destination,observation""",
            (key,run,revision,revision,*(scope or ()))).fetchone()
        if row is None:
            return False
        task, account, target, raw = row
        obs = json.loads(raw)
        gate = obs.get('gate')
        ticket = obs.get('ticket_id')
        if obs.get('reason')=='cleanup_recovery' and type(ticket) is int:
            linked = db.execute(f"""UPDATE backup_conflict
                SET archived=1,decision='changed',claim=NULL,approval_stamp=NULL
                WHERE {RECOVERY_ROW} AND id=? AND last_run=? AND (task,account,destination)=(?,?,?)
                  AND json_extract(observation,'$.reason')='cleanup'
                RETURNING json_extract(observation,'$.gate')""",
                (ticket,run,task,account,target)).fetchone()
            gate = linked[0] if linked else None
        if gate is not None:
            db.execute("""INSERT OR IGNORE INTO cleanup_completed_gate(task,account,destination,gate)
                VALUES(?,?,?,?)""", (task,account,target,gate))
        return True

    if db.in_transaction:
        return apply()
    with db:
        db.execute('BEGIN IMMEDIATE')
        return apply()


def select_action(db, task_id, task, key, run, choice, *, active_run=None, revision=None):
    if choice=='acknowledge-recovery':
        return acknowledge_recovery(db, key, run, scope=(task_id,task.identity,destination(task)),revision=revision)
    if choice=='dismiss':
        return db.execute("""UPDATE backup_conflict SET archived=1,grouped=1,decision='open',keep=0
            WHERE id=? AND last_run=? AND (task,account,destination)=(?,?,?) AND archived=0 AND
            ((decision='open' AND grouped=1) OR (decision='keep' AND grouped=0 AND
            json_extract(observation,'$.reason')='unverified' AND json_extract(observation,'$.actual')>0
            AND json_extract(observation,'$.actual')=json_extract(observation,'$.expected')))""",
            (key,run,task_id,task.identity,destination(task))).rowcount==1
    if choice not in ('open','keep','save','retry','verify','allow-delete'):
        return False
    row = db.execute("""SELECT observation, decision FROM backup_conflict WHERE NOT (grouped=1 AND archived=1) AND id=? AND last_run=?
                     AND task=? AND account=? AND destination=?""",
                     (key,run,task_id,task.identity,destination(task))).fetchone()
    if row is None or row[1] in ('running','saved','changed','interrupted','verified'):
        return False
    obs = json.loads(row[0])
    if choice=='verify' and (row[1] not in ('open','keep','mismatch')
                             or not verification_eligible(obs,task_settings(task))):
        return False
    if choice=='retry' and (row[1]!='open' or not single_retry_eligible(obs,task_settings(task))):
        return False
    approval = None
    if choice=='allow-delete':
        gate = local_delete_gate(obs,task_settings(task))
        if row[1]!='open' or gate is None:
            return False
        approval = local_delete_stamp(db,(task_id,task.identity,destination(task)),gate)
        if approval is None:
            return False
        choice = 'allow_delete'
    if row[1]=='allow_delete' and choice not in ('open','keep'):
        return False
    if choice=='save' and (not obs.get('can_save') or
                           obs.get('settings')!=json.dumps(task.model_dump(exclude={'display_name'}),sort_keys=True)):
        return False
    return db.execute("""UPDATE backup_conflict SET decision=?,keep=?,approval_stamp=?,retry_revoked=0,grouped=CASE WHEN grouped=1 THEN 0 ELSE grouped END,excluded_run=COALESCE(?,(
                      SELECT run FROM inventory_scan WHERE task=? AND state='scanning'
                      ORDER BY rowid DESC LIMIT 1)) WHERE id=?
                      AND last_run=? AND decision=? AND archived=0 AND (? IS NULL OR action_revision=?)""",
                      (choice,choice=='keep',approval,active_run,task_id,key,run,row[1],revision,revision)).rowcount==1

"""Scoped, version-checked views and batch actions for the conflict workspace."""
import json
import secrets
import time

from . import backup_conflicts as conflicts
from .config import Conflict


REASON = "COALESCE(json_extract(observation,'$.reason'),'')"
SOURCE = "backup_conflict WHERE (task,account,destination)=(?,?,?)"
CLEANUP = f"{REASON} IN ('cleanup','cleanup_recovery')"
RULE = "json_extract(observation,'$.rule')"
CLEANUP_PENDING = {
    'local': "decision='allow_delete' AND " + RULE + "=?",
    'cloud': "decision='retry' AND " + RULE + " IN (?,?,?)",
    'isolation': "decision='retry' AND " + RULE + " IN (?,?)",
}
PENDING_RULES = (conflicts.LOCAL_DELETE, *sorted(conflicts.CLOUD_RETRY_RULES),
                 *sorted(conflicts.ISOLATION_RETRY_RULES))
QUEUED = "decision IN ('keep','save','verify','running')"
VIEWS = {
    'manual': f"{conflicts.TASK_VISIBLE} AND NOT ({CLEANUP}) AND {REASON}!='transfer' AND NOT ({QUEUED})",
    'imports': conflicts.IMPORTS,
    'queue': f"archived=0 AND {QUEUED} AND NOT ({CLEANUP}) AND {REASON}!='transfer'",
    'cleanup': f"{conflicts.TASK_VISIBLE} AND {CLEANUP}",
    'hidden': conflicts.HIDDEN,
    'history': conflicts.HISTORY,
    'transfers': f"{conflicts.TASK_VISIBLE} AND {REASON}='transfer'",
}
MANUAL_FILTERS = {
    'size': f"{REASON}='size'",
    'unverified': f"{REASON}='unverified'",
    'metadata': f"{REASON} IN ('xmp','xmp_preserved')",
}
ACTIONS = {
    'manual': {'keep','verify','save','open'},
    'imports': {'verify','save','dismiss'},
    'queue': {'open','verify','dismiss'},
    'cleanup': {'keep','retry','open','allow-delete','review'},
    'hidden': {'restore'},
}
PAGE_SIZES = (10, 20, 50, 100, 200)
OPS = {'conflict-workspace-counts','conflict-workspace-list','conflict-workspace-selection',
       'conflict-workspace-preview','conflict-workspace-apply','conflict-workspace-discard'}
FIELDS = ('id','run','decision')
BATCH_LIMIT = 80
SNAPSHOT_CHUNK = 500
SNAPSHOT_TTL = 30 * 60
MAX_SNAPSHOTS = 12
SINGLE_ACTIONS = {'retry','allow-delete'}
REVIEW_FIELDS = ('local_only','single_retry','queued','stale','blocked')


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS conflict_selection (
            token TEXT PRIMARY KEY, task TEXT NOT NULL, account TEXT NOT NULL, destination TEXT NOT NULL,
            version TEXT NOT NULL, view TEXT NOT NULL, reason TEXT NOT NULL, touched INTEGER NOT NULL,
            choice TEXT, preview TEXT, eligible INTEGER NOT NULL DEFAULT 0, cursor INTEGER NOT NULL DEFAULT 0,
            processed INTEGER NOT NULL DEFAULT 0, next_step INTEGER NOT NULL DEFAULT 0,
            updated INTEGER NOT NULL DEFAULT 0, changed INTEGER NOT NULL DEFAULT 0, unavailable INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS conflict_selection_row (
            token TEXT NOT NULL, id INTEGER NOT NULL, run TEXT NOT NULL, decision TEXT NOT NULL,
            eligible INTEGER NOT NULL DEFAULT 0, revision INTEGER, PRIMARY KEY(token,id));
        CREATE TRIGGER IF NOT EXISTS conflict_selection_drop_rows AFTER DELETE ON conflict_selection
        BEGIN DELETE FROM conflict_selection_row WHERE token=OLD.token; END;
    """)
    if not any(row[1]=='revision' for row in db.execute('PRAGMA table_info(conflict_selection_row)')):
        db.execute('ALTER TABLE conflict_selection_row ADD COLUMN revision INTEGER')
    db.execute("""CREATE TABLE IF NOT EXISTS conflict_workspace_revision (
        task TEXT NOT NULL, account TEXT NOT NULL, destination TEXT NOT NULL,
        revision INTEGER NOT NULL, PRIMARY KEY (task,account,destination))""")
    # The backup engine writes via a separate connection. Track row changes
    # in the same transaction instead of inferring them from counts or stages.
    for event, row, when in (
        ('INSERT', 'NEW', ''),
        ('DELETE', 'OLD', ''),
        ('UPDATE', 'NEW', """WHEN NEW.last_run IS NOT OLD.last_run
            OR NEW.observation IS NOT OLD.observation OR NEW.decision IS NOT OLD.decision
            OR NEW.archived IS NOT OLD.archived OR NEW.grouped IS NOT OLD.grouped
            OR NEW.keep IS NOT OLD.keep OR NEW.retry_revoked IS NOT OLD.retry_revoked
            OR NEW.blocked_copy IS NOT OLD.blocked_copy OR NEW.cleanup_outcome IS NOT OLD.cleanup_outcome"""),
    ):
        db.execute(f"""CREATE TRIGGER IF NOT EXISTS conflict_workspace_on_{event.lower()}
            AFTER {event} ON backup_conflict {when}
            BEGIN
              INSERT INTO conflict_workspace_revision(task,account,destination,revision)
              VALUES ({row}.task,{row}.account,{row}.destination,1)
              ON CONFLICT(task,account,destination) DO UPDATE SET revision=revision+1;
            END""")


def view_revision(db, scope):
    row = db.execute("""SELECT revision FROM conflict_workspace_revision
        WHERE (task,account,destination)=(?,?,?)""",scope).fetchone()
    return row[0] if row else 0


def condition(view, reason):
    if not isinstance(view,str) or view not in VIEWS or not isinstance(reason,str):
        raise ValueError
    if reason:
        if view!='manual' or reason not in MANUAL_FILTERS:
            raise ValueError
        return f"{VIEWS[view]} AND ({MANUAL_FILTERS[reason]})"
    return VIEWS[view]


def item(row):
    return dict(zip(FIELDS,row[:3]))


def verification_plan(db, scope, settings):
    candidates = conflicts.verification_candidates(db,scope,settings)
    if candidates:
        return dict(count=len(candidates),through=candidates[-1],revision=view_revision(db,scope))


def view_counts(db, scope):
    predicates = [*VIEWS.values(), *(f"{VIEWS['cleanup']} AND {p}" for p in CLEANUP_PENDING.values())]
    queries = ', '.join(f'count(*) FILTER (WHERE {predicate})' for predicate in predicates)
    counts = db.execute(f'SELECT {queries} FROM {SOURCE}',(*PENDING_RULES,*scope)).fetchone()
    return dict(zip(VIEWS,counts), cleanup_pending=dict(zip(CLEANUP_PENDING,counts[len(VIEWS):])))


def list_page(db, scope, settings, view, predicate, offset, size):
    total, = db.execute(f'SELECT count(*) FROM {SOURCE} AND {predicate}',scope).fetchone()
    if offset >= total:
        offset = max(0,((total-1)//size)*size)
    order = """CASE decision WHEN 'allow_delete' THEN 0 WHEN 'retry' THEN 1 ELSE 2 END, """ if view=='cleanup' else ''
    rows = db.execute(f"""SELECT id,last_run,keep,observation,decision,grouped,retry_revoked,action_revision,blocked_copy,cleanup_outcome FROM {SOURCE}
                        AND {predicate} ORDER BY {order}id DESC LIMIT ? OFFSET ?""",(*scope,size,offset))
    def describe(row):
        row_data=conflicts.describe_record(db,scope,settings,row,imports=view=='imports')
        if row_data.get('can_save'):
            row_data['can_save']=json.loads(row[3]).get('settings')==settings
        return row_data
    return dict(rows=[describe(row) for row in rows],total=total,offset=offset)


def selection(db, scope, predicate):
    return [dict(item(row),revision=row[3]) for row in db.execute(f"""SELECT id,last_run,decision,action_revision FROM {SOURCE}
        AND {predicate} AND decision NOT IN ('running','interrupted') ORDER BY id DESC""",scope)]


def permitted(view, choice, decision, obs, grouped, settings):
    if choice=='restore':
        return True   # The server's hidden view already constrains eligibility.
    if choice=='dismiss':
        return view=='imports' or (decision=='keep' and grouped==0 and obs.get('reason')=='unverified'
                                   and bool(obs.get('actual')) and obs['actual']==obs.get('expected'))
    if choice=='open':
        return decision in ('save','keep','retry','verify','allow_delete')
    if choice=='keep':
        return decision=='open'
    if choice=='verify':
        return decision in ('open','keep','mismatch') and bool(conflicts.verification_eligible(obs,settings))
    if choice=='save':
        return decision in ('open','mismatch') and obs.get('can_save') and obs.get('settings')==settings
    if choice=='retry':
        return decision=='open' and conflicts.single_retry_eligible(obs,settings)
    return decision=='open' and conflicts.local_delete_gate(obs,settings) is not None


def review_category(db, scope, decision, obs, settings):
    if obs.get('can_retry') and not conflicts.retry_eligible(obs,settings):
        return 'stale'
    if decision in ('retry','allow_delete','running'):
        return 'queued'
    if decision=='open':
        if obs.get('rule')==conflicts.LOCAL_DELETE:
            gate = conflicts.local_delete_gate(obs,settings)
            if gate is not None and any(conflicts.local_original_stamps(db,scope,gate)):
                return 'local_only'
        elif conflicts.single_retry_eligible(obs,settings):
            return 'single_retry'
    return 'blocked'


def plan(db, scope, settings, view, predicate, choice, items):
    candidates = {r[0]:r[1:] for r in db.execute(f"""SELECT id,last_run,decision,observation,grouped,action_revision
        FROM {SOURCE} AND {predicate} AND id IN (SELECT value FROM json_each(?))""",
        (*scope,json.dumps([entry['id'] for entry in items])))}
    eligible = []
    changed = unavailable = 0
    review = dict.fromkeys(REVIEW_FIELDS,0) if choice=='review' else None
    for entry in items:
        row=candidates.get(entry['id'])
        if row is None or row[:2]!=(entry['run'],entry['decision']) or (
                'revision' in entry and row[4]!=entry['revision']):
            changed += 1
            continue
        obs = json.loads(row[2])
        if review is not None:
            review[review_category(db,scope,row[1],obs,settings)] += 1
            eligible.append(entry)
            continue
        allowed = permitted(view,choice,row[1],obs,row[3],settings)
        if allowed and choice=='allow-delete':
            gate = conflicts.local_delete_gate(obs,settings)
            allowed = conflicts.local_delete_stamp(db,scope,gate) is not None
        if allowed:
            eligible.append(entry)
        else:
            unavailable += 1
    result = dict(eligible=eligible,changed=changed,unavailable=unavailable)
    if review is not None:
        result['review'] = review
    return result

def apply(db, scope, task, active_run, choice, preview):
    updated = 0
    for entry in preview['eligible']:
        if choice in ('dismiss','restore'):
            ok=db.execute("""UPDATE backup_conflict SET archived=? WHERE (task,account,destination)=(?,?,?)
                AND id=? AND last_run=? AND decision=?""",
                (int(choice=='dismiss'),*scope,entry['id'],entry['run'],entry['decision'])).rowcount==1
        else:
            ok=conflicts.select_action(db,scope[0],task,entry['id'],entry['run'],choice,active_run=active_run,
                                       revision=entry.get('revision'))
        updated += int(ok)
    changed=preview['changed']+len(preview['eligible'])-updated
    return dict(updated=updated,changed=changed,unavailable=preview['unavailable'])


def validate_items(items):
    if not isinstance(items,list) or not 1<=len(items)<=BATCH_LIMIT:
        raise ValueError
    seen=set()
    for entry in items:
        if (not isinstance(entry,dict) or set(entry) not in (set(FIELDS),set(FIELDS)|{'revision'}) or type(entry['id']) is not int
                or not 0<entry['id']<2**63 or entry['id'] in seen or ('revision' in entry and not valid_revision(entry['revision'])) or not all(
                    isinstance(entry[k],str) for k in ('run','decision'))):
            raise ValueError
        seen.add(entry['id'])


def valid_revision(value):
    return type(value) is int and 0<=value<2**63


def create_snapshot(db, scope, version, view, reason, predicate, now):
    db.execute("DELETE FROM conflict_selection WHERE touched<=?",(now-SNAPSHOT_TTL,))
    # A new selection may replace an idle or completed one for this task only.
    db.execute("""DELETE FROM conflict_selection WHERE token IN (
        SELECT token FROM conflict_selection WHERE (task,account,destination)=(?,?,?)
        AND (next_step=0 OR processed=eligible)
        ORDER BY touched, rowid LIMIT max(0,(SELECT count(*) FROM conflict_selection
          WHERE (task,account,destination)=(?,?,?))-?))""",
        (*scope,*scope,MAX_SNAPSHOTS-1))
    remaining, = db.execute("""SELECT count(*) FROM conflict_selection
        WHERE (task,account,destination)=(?,?,?)""",scope).fetchone()
    if remaining>=MAX_SNAPSHOTS:
        raise Conflict('本任务有未完成的批量操作，请先放弃剩余操作。')
    token = secrets.token_hex(16)
    db.execute("""INSERT INTO conflict_selection(token,task,account,destination,version,view,reason,touched)
        VALUES(?,?,?,?,?,?,?,?)""",(token,*scope,version,view,reason,now))
    db.execute(f"""INSERT INTO conflict_selection_row(token,id,run,decision,revision)
        SELECT ?,id,last_run,decision,action_revision FROM {SOURCE} AND {predicate}
            AND decision NOT IN ('running','interrupted')""",(token,*scope))
    items = [snapshot_item(row) for row in db.execute("""SELECT id,run,decision,revision FROM conflict_selection_row
        WHERE token=? ORDER BY id DESC""",(token,))]
    return dict(snapshot=token,count=len(items),items=items)


def snapshot_item(row):
    return dict(item(row),revision=row[3])


def load_snapshot(db, token, scope, version, view, reason, now):
    row = db.execute("""SELECT choice,preview,eligible,cursor,processed,next_step,updated,changed,unavailable
        FROM conflict_selection WHERE token=? AND (task,account,destination)=(?,?,?)
        AND version=? AND view=? AND reason=? AND touched>?""",
        (token,*scope,version,view,reason,now-SNAPSHOT_TTL)).fetchone()
    if row is None or db.execute('SELECT 1 FROM conflict_selection_row WHERE token=? AND revision IS NULL LIMIT 1',(token,)).fetchone():
        raise Conflict('筛选选择已失效，请重新选择。')
    return row


def preview_snapshot(db, token, scope, settings, view, predicate, choice, snapshot, now):
    if choice!='review' and snapshot[5]!=0:
        raise Conflict('该选择已有操作在提交，请先继续该操作。')
    if choice!='review':
        db.execute('UPDATE conflict_selection_row SET eligible=0 WHERE token=? AND eligible=1',(token,))
    aggregate = dict(eligible_count=0,changed=0,unavailable=0)
    if choice=='review':
        aggregate['review'] = dict.fromkeys(REVIEW_FIELDS,0)
    cursor = 0
    while True:
        rows = db.execute("""SELECT id,run,decision,revision FROM conflict_selection_row
            WHERE token=? AND id>? ORDER BY id LIMIT ?""",(token,cursor,SNAPSHOT_CHUNK)).fetchall()
        if not rows:
            break
        cursor = rows[-1][0]
        result = plan(db,scope,settings,view,predicate,choice,[snapshot_item(row) for row in rows])
        aggregate['eligible_count'] += len(result['eligible'])
        aggregate['changed'] += result['changed']
        aggregate['unavailable'] += result['unavailable']
        if choice=='review':
            for key in REVIEW_FIELDS:
                aggregate['review'][key] += result['review'][key]
        else:
            db.executemany("UPDATE conflict_selection_row SET eligible=1 WHERE token=? AND id=?",
                           ((token,entry['id']) for entry in result['eligible']))
    if choice!='review':
        preview = secrets.token_hex(16) if aggregate['eligible_count'] else None
        db.execute("""UPDATE conflict_selection SET choice=?,preview=?,eligible=?,touched=?
            WHERE token=?""",(choice,preview,aggregate['eligible_count'],now,token))
        if preview is not None:
            aggregate['preview'] = preview
    return aggregate


def apply_snapshot(db, token, scope, task, settings, view, predicate, choice, preview, step, snapshot, active_run, now):
    planned, key, total, cursor, processed, next_step, updated, changed, unavailable = snapshot
    if choice!=planned or key!=preview or step>next_step:
        raise Conflict('批量确认已失效，请重新检查。')
    # The row mutations and the cursor commit together. Replaying a lost response
    # returns progress without advancing to another batch or redoing any action.
    if step==next_step and processed<total:
        rows = db.execute("""SELECT id,run,decision,revision FROM conflict_selection_row
            WHERE token=? AND id>? AND eligible=1 ORDER BY id LIMIT ?""",(token,cursor,SNAPSHOT_CHUNK)).fetchall()
        if not rows:
            raise Conflict('批量记录已变化，请重新检查。')
        chosen = plan(db,scope,settings,view,predicate,choice,[snapshot_item(row) for row in rows])
        result = apply(db,scope,task,active_run,choice,chosen)
        cursor = rows[-1][0]
        processed += len(rows)
        next_step += 1
        updated += result['updated']
        changed += result['changed']
        unavailable += result['unavailable']
        db.execute("""UPDATE conflict_selection SET cursor=?,processed=?,next_step=?,updated=?,
            changed=?,unavailable=?,touched=? WHERE token=?""",
            (cursor,processed,next_step,updated,changed,unavailable,now,token))
    done = processed==total
    return dict(updated=updated,changed=changed,unavailable=unavailable,processed=processed,
                total=total,done=done,next_step=None if done else next_step)


def valid_token(token):
    return isinstance(token,str) and len(token)==32 and all(c in '0123456789abcdef' for c in token)


def dispatch(op, data, runner, catalog):
    base={'task_id','version'}
    count=op=='conflict-workspace-counts'
    listing=op=='conflict-workspace-list'
    selecting=op=='conflict-workspace-selection'
    discard=op=='conflict-workspace-discard'
    batch=not (count or listing or selecting or discard)
    writing=op=='conflict-workspace-apply'
    if not isinstance(data,dict):
        raise ValueError
    use_snapshot='snapshot' in data
    required=base | (set() if count or discard else {'view','reason'})
    if discard:
        required.add('batches')
        tokens=data.get('batches')
        if not isinstance(tokens,list) or not 1<=len(tokens)<=MAX_SNAPSHOTS or not all(map(valid_token,tokens)):
            raise ValueError
    if listing:
        required |= {'offset','limit'}
    if selecting and use_snapshot:
        required.add('snapshot')
        if data['snapshot'] is not True:
            raise ValueError
    if batch:
        required |= {'choice'}
        if use_snapshot:
            required.add('snapshot')
            if not valid_token(data['snapshot']):
                raise ValueError
            if writing:
                required.update(('preview','step'))
        else:
            required.add('items')
    if set(data)!=required or not all(isinstance(data[k],str) for k in base):
        raise ValueError
    if not (count or discard):
        view=data['view']
        predicate=condition(view,data['reason'])
    if listing and (type(data['limit']) is not int or data['limit'] not in PAGE_SIZES or
                    type(data['offset']) is not int or not 0<=data['offset']<2**63):
        raise ValueError
    if batch:
        choice=data['choice']
        if not isinstance(choice,str) or choice not in ACTIONS.get(view,()) or (writing and choice=='review'):
            raise ValueError
        if use_snapshot:
            if choice in SINGLE_ACTIONS or (writing and (not valid_token(data['preview'])
                    or type(data['step']) is not int or not 0<=data['step']<2**63)):
                raise ValueError
        else:
            validate_items(data['items'])
            if choice in SINGLE_ACTIONS and (len(data['items'])!=1 or 'revision' not in data['items'][0]):
                raise ValueError

    changes_snapshot = use_snapshot and (selecting or (batch and choice!='review'))
    with runner.lock, runner.db:
        snap=catalog.lookup(data['task_id']).config.read()
        if not snap.task or snap.version!=data['version']:
            raise Conflict
        db=runner.db
        db.execute('BEGIN IMMEDIATE' if writing or changes_snapshot or discard else 'BEGIN')
        task=snap.task
        scope=(data['task_id'],task.identity,conflicts.destination(task))
        settings=conflicts.task_settings(task)
        if discard:
            cleared=db.execute("""DELETE FROM conflict_selection WHERE (task,account,destination)=(?,?,?)
                AND next_step>0 AND processed<eligible AND touched>?
                AND token IN (SELECT value FROM json_each(?))""",
                (*scope,int(time.time())-SNAPSHOT_TTL,json.dumps(tokens))).rowcount
            return dict(cleared=cleared)
        if count:
            result=view_counts(db,scope)
            verification=verification_plan(db,scope,settings)
            if verification:
                result['verify_all']=verification
            result['batch_tokens']=[row[0] for row in db.execute("""SELECT token FROM conflict_selection
                WHERE (task,account,destination)=(?,?,?) AND next_step>0 AND processed<eligible AND touched>?""",
                (*scope,int(time.time())-SNAPSHOT_TTL))]
            result['unfinished_batches']=len(result['batch_tokens'])
            return result
        if listing:
            return list_page(db,scope,settings,view,predicate,data['offset'],data['limit'])
        now = int(time.time()) if use_snapshot else 0
        if selecting:
            if use_snapshot:
                return create_snapshot(db,scope,data['version'],view,data['reason'],predicate,now)
            return dict(items=selection(db,scope,predicate))
        active_run = runner.current.id if runner.current else None
        if use_snapshot:
            token = data['snapshot']
            snapshot = load_snapshot(db,token,scope,data['version'],view,data['reason'],now)
            if writing:
                return apply_snapshot(db,token,scope,task,settings,view,predicate,choice,
                                      data['preview'],data['step'],snapshot,active_run,now)
            return preview_snapshot(db,token,scope,settings,view,predicate,choice,snapshot,now)
        preview=plan(db,scope,settings,view,predicate,choice,data['items'])
        if not writing:
            return preview
        return apply(db,scope,task,active_run,choice,preview)

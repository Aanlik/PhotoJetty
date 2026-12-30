"""Regression checks for confirmed cross-window and history boundaries."""
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from app.runner import Runner
import sqlite3
import time
import test_conflict_workspace
from test_core_safety import _make_volume


class ReviewWorkspace(TestCase):
    def setUp(self):
        self.fixture = t = test_conflict_workspace.ConflictWorkspaceTest()
        self.addCleanup(t.doCleanups)
        t.setUp()

    def test_history_filters_before_paging_and_keeps_last_real_backup(self):
        t = self.fixture
        other = t.other_scope['task_id']
        for i in range(51):
            key = f'{i:024x}'
            action = 'auth' if i else 'backup'
            t.db.execute("INSERT INTO runs(id,action,started,stage) VALUES(?,?,?,'completed')",
                         (key,action,int(time.time())))
            t.db.execute("""INSERT INTO run_events(run_id,account_id,action,at,code,task_id)
                            VALUES(?,?,?,?,'running',?)""",
                         (key,t.task.identity,action,int(time.time()),'primary' if i else other))
        state = t.client.get('/api/state').json()
        self.assertTrue(state['historyMore'])
        self.assertEqual(len(state['history']),50)
        self.assertEqual(state['latestBackup']['id'],'0'*24)
        for task_id, offset in [(other,0),(None,50)]:
            page = t.post('run-history',dict(task_id=task_id,offset=offset)).json()
            self.assertEqual([r['id'] for r in page['rows']],['0'*24])
            self.assertFalse(page['more'])
        self.assertEqual(t.post('run-history',dict(task_id=None,offset=-1)).status_code,422)
        t.post('run-logs-clear',dict(run_id='0'*24))
        self.assertEqual(t.post('run-logs-export',dict(run_id='0'*24)).status_code,404)

    def test_verify_all_rejects_equal_count_and_high_water_with_different_members(self):
        t = self.fixture
        t.observe([t.media(i) for i in (1,2,3)])
        t.db.execute("UPDATE backup_conflict SET grouped=1,archived=(id=1)")
        old = t.call('counts')['verify_all']
        t.db.execute("UPDATE backup_conflict SET archived=(id=2)")
        fresh = t.call('counts')['verify_all']
        self.assertEqual((old['count'],old['through']), (fresh['count'],fresh['through']))
        self.assertEqual(t.post('conflict-verify-all',t.scope|old).status_code,409)
        self.assertEqual(t.post('conflict-verify-all',t.scope|fresh).json(),{'updated':2})
        self.assertEqual([t.get(i)[0] for i in (1,2,3)], ['verify','open','verify'])

    def test_retired_retry_does_not_rearm_with_an_old_record_version(self):
        t = self.fixture
        for key, rule in enumerate(('按清单删除','隔离未认领文件'),1):
            from icloudpd.photojetty_inventory import encode
            t.observe([t.media(key,reason='cleanup',rule=rule,can_retry=True,cleanup_settings=t.settings,
                gate=encode([rule,f'asset-{key}','v',f'/archive/file-{key}.jpg',{'name':'z'},[1,2,3],t.settings,None]))])
            def current():
                return next(x for x in t.call('selection','cleanup')['items'] if x['id']==key)
            stale=current()
            self.assertEqual(t.call('apply','cleanup',choice='retry',items=[stale])['updated'],1)
            self.assertEqual(t.call('apply','cleanup',choice='open',items=[current()])['updated'],1)
            self.assertEqual(t.call('apply','cleanup',choice='retry',items=[stale])['changed'],1)
            self.assertEqual(t.get(key)[0],'open')
            self.assertEqual(t.call('apply','cleanup',choice='retry',items=[current()])['updated'],1)

    def test_global_recovery_revision_changes_even_with_same_count(self):
        t = self.fixture
        t.observe([t.media(1,reason='cleanup',rule='下载后删除云端原件')],task_id=t.other_scope['task_id'])
        t.db.execute("UPDATE backup_conflict SET decision='interrupted'")
        state = lambda: t.client.get('/api/state').json()
        fetch = lambda: t.post('cleanup-recovery-list',{'before':None}).json()['rows'][0]
        before, old = state(), fetch()
        t.db.execute("UPDATE backup_conflict SET observation=json_set(observation,'$.detail','新证据')")
        after, fresh = state(), fetch()
        self.assertEqual(after['cleanupRecoveryCount'],before['cleanupRecoveryCount'])
        self.assertGreater(after['cleanupRecoveryRevision'],before['cleanupRecoveryRevision'])
        self.assertEqual(fresh['run'],old['run'])
        for row, status in ((old,409),(fresh,200)):
            result=t.post('cleanup-recovery-ack',{k:row[k] for k in ('id','run','revision')})
            self.assertEqual(result.status_code,status)

    def test_discard_preserves_commits_and_other_tasks_can_select(self):
        t = self.fixture
        t.observe([t.media(i,reason='size',actual=9) for i in range(1,8)])
        def batch():
            chosen=t.call('selection','manual',snapshot=True)
            args=dict(choice='keep',snapshot=chosen['snapshot'])
            plan=t.call('preview','manual',**args)
            return dict(t.scope,view='manual',reason='',**args,preview=plan['preview'])
        with patch('app.conflict_workspace.MAX_SNAPSHOTS',2), patch('app.conflict_workspace.SNAPSHOT_CHUNK',2):
            batches=[batch()]
            self.assertEqual(t.post('conflict-workspace-apply',dict(batches[0],step=0)).json()['updated'],2)
            confirmed=t.call('counts')['batch_tokens']
            batches.append(batch())
            self.assertEqual(t.post('conflict-workspace-apply',dict(batches[1],step=0)).json()['updated'],2)
            self.assertEqual(t.call('counts')['unfinished_batches'],2)
            other=t.post('conflict-workspace-selection',dict(t.other_scope,view='manual',reason='',snapshot=True))
            self.assertEqual(other.status_code,200)
            self.assertEqual(t.call('discard',batches=confirmed),{'cleared':1})
            self.assertEqual(t.call('counts')['unfinished_batches'],1)
            self.assertEqual(t.call('counts')['queue'],4)
            self.assertEqual(t.call('counts')['manual'],3)
            self.assertEqual(t.post('conflict-workspace-apply',dict(batches[0],step=1)).status_code,409)
            self.assertEqual(t.post('conflict-workspace-apply',dict(batches[1],step=1)).status_code,200)

    def test_snapshot_items_match_rows_and_reject_rearmed_decision(self):
        t = self.fixture
        t.observe([t.media(i,reason='size',actual=9) for i in range(1,12)])
        snap = t.call('selection','manual',snapshot=True)
        current = t.call('list','manual',offset=0,limit=20)['rows']
        self.assertEqual(snap['items'],[{k:r[k] for k in ('id','run','decision','revision')} for r in current])
        query = dict(choice='save',snapshot=snap['snapshot'])
        plan = t.call('preview','manual',**query)
        self.assertEqual(plan['eligible_count'],11)
        t.call('apply','manual',choice='save',items=snap['items'][-1:])
        t.call('apply','queue',choice='open',items=t.call('selection','queue')['items'])
        result = t.call('apply','manual',**query,preview=plan['preview'],step=0)
        self.assertEqual((result['updated'],result['changed'],t.get(1)[0]),(10,1,'open'))

    def test_retention_checks_editor_baseline_and_reports_cleanup_failure(self):
        t = self.fixture
        def strategy(log,notice):
            return dict(log_retention_days=log,notice_retention_days=notice)
        def save(expected,settings):
            return t.post('retention-save',dict(expected=expected,settings=settings))
        with sqlite3.connect(t.root/'run_logs.db',isolation_level=None) as db:
            db.execute("INSERT INTO run_logs(run_id,at,level,category,message) VALUES(?,?,?,?,?)",
                       ('a'*24,int(time.time())-45*86400,'info','system','fixture'))
            self.assertEqual(save(strategy(30,30),strategy(90,30)).status_code,200)
            self.assertEqual(save(strategy(30,30),strategy(30,60)).status_code,409)
            self.assertEqual(t.post('retention-read',{}).json(),strategy(90,30))
            self.assertEqual(db.execute('SELECT count(*) FROM run_logs').fetchone()[0],1)
            db.execute("CREATE TRIGGER fail_delete BEFORE DELETE ON run_logs BEGIN SELECT RAISE(ABORT,'fixture'); END")
            result = save(strategy(90,30),strategy(15,60)).json()
            self.assertEqual(result['cleanup_failed'],['logs'])
            self.assertEqual(t.post('retention-read',{}).json(),strategy(15,60))
            self.assertEqual(db.execute('SELECT count(*) FROM run_logs').fetchone()[0],1)
            db.execute('DROP TRIGGER fail_delete')
            result = save(strategy(15,60),strategy(15,60)).json()
            self.assertEqual((result['cleanup_failed'],result['logs_deleted']),([],1))


class ReviewRunClear(TestCase):
    def test_run_crossing_cutoff_retains_summary_until_end_expires(self):
        with TemporaryDirectory() as temp:
            root = Path(temp)
            runner = Runner(root,_make_volume(root),lambda *args:None)
            self.addCleanup(runner.close)
            cutoff = int(time.time()) - 86400
            key = 'a'*24
            runner.db.execute("INSERT INTO runs(id,action,started,stage) VALUES(?,'auth',?,'completed')",
                              (key,cutoff-600))
            for code, at in [('running',cutoff-600),('completed',cutoff+600)]:
                runner.db.execute("""INSERT INTO run_events(run_id,account_id,action,at,code)
                                     VALUES(?,'fixture','auth',?,?)""",(key,at,code))
                runner.logs_db.execute("""INSERT INTO run_logs(run_id,at,level,category,message)
                                          VALUES(?,?,'info','system',?)""",(key,at,code))
            result = runner.prune_logs(max_age_days=1)
            self.assertEqual((result['logs_deleted'],result['events_deleted']),(1,0))
            self.assertEqual(runner.history()[0]['id'],key)
            page = runner.get_run_logs(key)
            self.assertTrue(page['history_pruned'])
            self.assertEqual([r['message'] for r in page['rows']],['completed'])
            with patch('time.time',return_value=cutoff+86400+1200):
                result = runner.prune_logs(max_age_days=1)
            self.assertEqual((result['logs_deleted'],result['events_deleted']),(1,2))
            self.assertEqual(runner.history(),[])


    def test_scheduled_run_log_deletion_waits_for_reconciliation(self):
        with TemporaryDirectory() as temp:
            root=Path(temp)
            runner=Runner(root,_make_volume(root),lambda *args:None)
            try:
                from app.config import Task
                task=Task.parse(dict(folder='Photos',email='fixture@example.invalid',region='com',videos=True))
                claim='reserved:'+'b'*32
                runner.db.execute("""INSERT INTO schedule_state(task_id,account_id,version,due,claim,claimed_at)
                    VALUES('primary',?,'v1','100',?,100)""",(task.identity,claim))
                with patch('app.runner.threading.Thread'):
                    key=runner.start_scheduled(task,claim)
                runner.record_log(runner.current,'测试备份日志')
                with runner.lock:
                    runner._settle(task,runner.current,'completed',None)
                logs=runner.get_run_logs(key)['rows']
                self.assertTrue(logs)
                with self.assertRaises(BlockingIOError):
                    runner.clear_run_logs(key)
                runner.run_logs.append('other','INFO another run')
                self.assertEqual(runner.clear_run_logs()['protected_runs'],1)
                self.assertEqual(runner.get_run_logs(key)['rows'],logs)
                self.assertEqual(runner.get_run_logs('other')['rows'],[])
                runner.logs_db.execute('UPDATE run_logs SET at=at-172800 WHERE run_id=?',(key,))
                runner.db.execute('UPDATE runs SET started=started-172800 WHERE id=?',(key,))
                runner.db.execute('UPDATE run_events SET at=at-172800 WHERE run_id=?',(key,))
                self.assertEqual(runner.prune_logs(max_age_days=1)['logs_deleted'],0)
                self.assertEqual(len(runner.get_run_logs(key)['rows']),len(logs))
                self.assertEqual(len(runner.history()),1)
                runner.db.execute("UPDATE schedule_state SET claim=NULL WHERE task_id='primary'")
                self.assertEqual(runner.prune_logs(max_age_days=1)['logs_deleted'],len(logs))
                self.assertEqual(runner.get_run_logs(key)['rows'],[])
                self.assertEqual(runner.history(),[])
            finally:
                runner.close()

import unittest
from pathlib import Path

from app.cli_policy import validate_argv
from app.config import Task
from app.engine import command


class DownloadPolicyTests(unittest.TestCase):
    def test_cleanup_policy_does_not_block_or_arm_the_download_command(self):
        for options in (dict(auto_delete=True), dict(auto_delete=True, xmp_sidecar=True),
                        dict(delete_after_download=True),
                        dict(prune_orphans=True), dict(keep_icloud_recent_days=1),
                        dict(delete_list='delete.txt')):
            with self.subTest(options=options):
                task = Task.parse(dict(email='example@example.com', region='com', videos=True,
                                       folder='Photos', advanced=options))
                argv=command(task, 'backup', Path('/tmp/session'))
                self.assertEqual('--xmp-sidecar' in argv, options != dict(auto_delete=True))
                self.assertFalse(set(argv)&{'--auto-delete','--delete-list','--delete-after-download','--keep-icloud-recent-days','--prune-orphans'})
                self.assertTrue(task.advanced.has_destructive())

    def test_argv_cannot_grant_delete_permission(self):
        base = ['python','-P','-m','starters.icloudpd']
        for flags in (['--auto-delete'], ['--album','--delete-after-download']):
            with self.assertRaises(ValueError):
                validate_argv('backup', base+flags, allow_destructive=True)


class ConflictTests(unittest.TestCase):
    def test_decision_only_applies_to_same_observation(self):
        import sqlite3
        from app import backup_conflicts as c
        task = Task.parse(dict(email='example@example.com', region='com', videos=True, folder='Photos'))
        with sqlite3.connect(':memory:') as db:
            c.init(db)
            record = dict(asset='a',version='v',path='p',expected=5,actual=1,reason='size')
            c.observe(db,'primary',task,'one',[record])
            key=c.records(db,'primary',task)[0]['id']
            c.observe(db,'primary',task,'two',[record])
            self.assertFalse(c.decide(db,'primary',task,key,'one',True))
            self.assertTrue(c.decide(db,'primary',task,key,'two',True))
            c.observe(db,'primary',task,'three',[dict(record,version='new')])
            self.assertEqual([r['keep'] for r in c.records(db,'primary',task)], [False,True])


    def test_bulk_includes_actionable_ungrouped_components(self):
        import sqlite3
        from app import backup_conflicts as c
        task = Task.parse(dict(email='example@example.com', region='com', videos=True, folder='Photos'))
        with sqlite3.connect(':memory:') as db:
            c.init(db)
            settings = c.task_settings(task)
            pairs = [
                ('photo.HEIC','AssetVersionSize:original','open',5),
                ('photo.MOV','LivePhotoVersionSize:original','open',5),
                ('retry.MOV','LivePhotoVersionSize:original','mismatch',5),
                ('wrong-size.MOV','LivePhotoVersionSize:original','open',3),
                ('other.HEIC','AssetVersionSize:original','mismatch',5),
                ('kept.MOV','LivePhotoVersionSize:original','keep',5),
            ]
            for i,(path,component,decision,actual) in enumerate(pairs,1):
                c.observe(db,'primary',task,'old',[dict(path=path,component=component,zone={'z':1},
                    asset='a',master='m',version='v',resource='r',reason='unverified',
                    expected=5,actual=actual,stamp=[1],settings=settings)])
                db.execute('UPDATE backup_conflict SET decision=? WHERE id=?',(decision,i))
            scope=('primary',task.identity,c.destination(task))
            ids=c.verification_candidates(db,scope,settings)
            self.assertEqual(ids,[1,2,3])
            c.queue_verification(db,scope,ids,'current')
            self.assertEqual(db.execute("SELECT id,excluded_run FROM backup_conflict WHERE decision='verify'").fetchall(),
                             [(1,'current'),(2,'current'),(3,'current')])


class InventoryHistoryTests(unittest.TestCase):
    def test_compaction_and_bounded_pages(self):
        import json, sqlite3
        from app import backup_conflicts as c
        task = Task.parse(dict(email='example@example.com',region='com',videos=True,folder='Photos'))
        db=sqlite3.connect(':memory:',isolation_level=None)
        c.init(db)
        for run,zone,complete in [('old','A',True),('other','B',True),('latest','A',True),('partial','A',False)]:
            c.begin_scan(db,'primary',task,run)
            db.execute("UPDATE inventory_scan SET zone=? WHERE run=?",(zone,run))
            db.execute("INSERT INTO inventory_asset VALUES(?,?,?,?,?)",(run,zone,'asset','master','version'))
            c.finish_scan(db,run,'completed',complete)
        self.assertEqual({row[0] for row in db.execute("SELECT run FROM inventory_asset")},
                         {'other','latest','partial'})
        self.assertEqual(db.execute("SELECT state,full_scan,membership_retained FROM inventory_scan WHERE run='old'").fetchone(),
                         ('completed',1,0))
        observations=[dict(asset=str(i),settings='private',stamp=[1],path='x',reason='size') for i in range(30)]
        c.observe(db,'primary',task,'latest',observations)
        first=c.records(db,'primary',task)
        second=c.records(db,'primary',task,before=first[19]['id'])
        self.assertEqual(c.count(db,'primary',task),30)
        self.assertEqual(len(first),21)
        self.assertEqual(len(second),10)
        self.assertFalse(set(r['id'] for r in first[:20])&set(r['id'] for r in second))
        self.assertFalse({'settings','stamp'} & first[0].keys())
        db.close()


class IncompleteEvidenceTests(unittest.TestCase):
    def test_complete_listing_distinguishes_pending_assets_from_failed_assets(self):
        from app.runner import build_run_summary
        task=Task.parse(dict(email='test@example.invalid',region='com',videos=True,folder='archive'))
        for stage,failed,listing,scope in [('incomplete',2,True,'full'),
                                          ('pending_verification',0,True,'full'),
                                          ('incomplete',2,False,'incomplete')]:
            result=build_run_summary(task,'backup',stage,{},10,20,engine_summary=dict(
                listing_complete=listing,assets_pending_import=2032,assets_failed=failed,assets_scanned=2034))
            self.assertEqual((result['scope'],result['completed_traversal'],result['pending_import'],result['failed_assets']),
                             (scope,listing,2032,failed))

    def test_nonzero_preserves_partial_evidence_without_masking_other_errors(self):
        import json,tempfile
        from unittest import mock
        from app import engine
        from app.runner import Job,Stop
        task=Task.parse(dict(email='test@example.invalid',region='com',videos=True,folder='archive'))
        with tempfile.TemporaryDirectory() as tmp:
            session=Path(tmp)
            for complete,failed,status in [(False,1,'incomplete'),(True,0,'failed')]:
                job=Job('backup',task.email,'primary',task.region)
                def exit_nonzero(*a,**kw):
                    (session/'.photojetty-summary.json').write_text(json.dumps(
                        dict(assets_failed=failed,assets_downloaded=2,listing_complete=complete)))
                    raise engine.EngineExit('failed')
                with mock.patch.object(engine.subprocess,'Popen'),mock.patch.object(engine,'drain'), \
                     mock.patch.object(engine,'exchange',side_effect=exit_nonzero),self.assertRaises(Stop) as stop:
                    engine.execute(task,'backup',session,job,tmp)
                self.assertEqual(stop.exception.status,status)
                self.assertEqual(job.engine_summary['assets_downloaded'],2)


class CleanupApprovalTests(unittest.TestCase):
    def test_old_settings_are_explained_without_blocking_current_approval(self):
        import sqlite3
        from types import SimpleNamespace
        from app import backup_conflicts as c
        from icloudpd.photojetty_cleanup import Cleanup

        task = Task.parse(dict(email='example@example.invalid', region='com',
                               folder='Photos', videos=True, advanced={'delete_list':'list.txt'}))
        edited = task.model_copy(update={'advanced':task.advanced.model_copy(
            update={'delete_list_max':1})})
        db = sqlite3.connect(':memory:', isolation_level=None)
        self.addCleanup(db.close)
        c.init(db)
        scope = ('primary', task.identity, c.destination(task))

        def review(config, run):
            settings = c.begin_scan(db, 'primary', config, run)
            cleanup = Cleanup(SimpleNamespace(db=db, run=run, scope=scope,
                                              zone='zone', volume=[1,2,3], settings=settings), {})
            self.assertFalse(cleanup.ticket('按清单删除', 'asset', 'rev', '/archive/photo.JPG',
                                            require_choice=True))
            db.execute('DROP TABLE cleanup_candidates')
            c.finish_scan(db, run, 'completed', False)

        review(task, 'before')
        old, = c.records(db, 'primary', edited)
        self.assertFalse(old['can_retry'])
        self.assertTrue(old['stale_cleanup'])
        self.assertFalse(c.select_action(db, 'primary', edited, old['id'], old['run'], 'retry'))

        review(edited, 'after')
        new, old = c.records(db, 'primary', edited)
        self.assertTrue(new['can_retry'])
        self.assertFalse(new['stale_cleanup'])
        self.assertFalse(old['can_retry'])
        self.assertTrue(c.select_action(db, 'primary', edited, new['id'], new['run'], 'retry'))
        self.assertEqual(c.records(db, 'primary', edited)[0]['decision'], 'retry')
        self.assertTrue(c.select_action(db, 'primary', edited, new['id'], new['run'], 'open'))
        self.assertEqual(c.records(db, 'primary', edited)[0]['decision'], 'open')

    def test_interrupted_cleanup_distinguishes_unmoved_and_partial_and_acknowledges(self):
        import json, sqlite3, tempfile
        from types import SimpleNamespace
        from app import backup_conflicts as c
        from icloudpd.photojetty_cleanup import Cleanup
        from icloudpd.photojetty_inventory import stamp

        task = Task.parse(dict(email='example@example.invalid', region='com',
                               folder='Photos', videos=True,
                               advanced={'prune_orphans': True, 'library': 'SharedSync'}))
        db = sqlite3.connect(':memory:', isolation_level=None)
        self.addCleanup(db.close)
        c.init(db)
        scope = ('primary', task.identity, c.destination(task))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            first = root / 'first.JPG'
            second = root / 'second.MOV'
            first.write_bytes(b'one')
            second.write_bytes(b'two')
            first_proof = stamp(first)
            second_proof = stamp(second)
            settings = c.begin_scan(db, 'primary', task, 'run1')
            rule = '隔离孤立文件'

            def make_cleanup(guard=lambda: None):
                db.execute('DROP TABLE IF EXISTS cleanup_candidates')
                inv = SimpleNamespace(db=db, run='run1', scope=scope, roots=[root],
                                      zone='zone', volume=[1,2,3], settings=settings, guard=guard)
                return Cleanup(inv, {'prune_orphans': True})

            # Pre-move failure (moved == 0): reverts approval to open without marking interrupted.
            gate_unmoved = json.dumps([rule, 'a1', 'r1', str(first), 'zone', [1,2,3], settings, None])
            obs1 = json.dumps(dict(gate=gate_unmoved, asset='a1', version='r1', path=str(first),
                                   reason='cleanup', rule=rule, detail='d', can_retry=True,
                                   cleanup_settings=settings))
            t1 = db.execute("""INSERT INTO backup_conflict(task,account,destination,observation,last_run,decision,approval_stamp)
                VALUES(?,?,?,?,?,'retry',NULL)""", (*scope, obs1, 'prev')).lastrowid
            stale_proof = list(first_proof)
            stale_proof[2] = first_proof[2] + 99
            with self.assertRaises(ValueError):
                make_cleanup().move_group(t1, [(first, stale_proof)], remove=False)
            self.assertEqual(db.execute('SELECT decision, claim, approval_stamp FROM backup_conflict WHERE id=?', (t1,)).fetchone(),
                             ('open', None, None))
            self.assertEqual(db.execute("SELECT count(*) FROM backup_conflict WHERE json_extract(observation,'$.reason')='cleanup_recovery'").fetchone()[0], 0)

            # Mid-batch failure (moved == 1): marks ticket interrupted with partial state and recovery_paths.
            gate_partial = json.dumps([rule, 'a2', 'r2', str(first), 'zone', [1,2,3], settings, None])
            obs2 = json.dumps(dict(gate=gate_partial, asset='a2', version='r2', path=str(first),
                                   reason='cleanup', rule=rule, detail='d', can_retry=True,
                                   cleanup_settings=settings))
            t2 = db.execute("""INSERT INTO backup_conflict(task,account,destination,observation,last_run,decision,approval_stamp)
                VALUES(?,?,?,?,?,'retry',NULL)""", (*scope, obs2, 'prev')).lastrowid
            calls = {'n': 0}
            def fail_after_first_move():
                calls['n'] += 1
                # Guard calls: 1 initial, 1 root setup, 1 before first move, 1 before second move.
                if calls['n'] >= 4:
                    raise RuntimeError('stop mid-batch')
            with self.assertRaises(RuntimeError):
                make_cleanup(guard=fail_after_first_move).move_group(
                    t2, [(first, first_proof), (second, second_proof)], remove=False)
            row = db.execute('SELECT decision, observation FROM backup_conflict WHERE id=?', (t2,)).fetchone()
            self.assertEqual(row[0], 'interrupted')
            parsed = json.loads(row[1])
            self.assertEqual(parsed['interrupted_state'], 'partial')
            self.assertTrue(parsed['recovery_paths'])
            self.assertFalse(first.exists())
            self.assertTrue(second.exists())
            self.assertEqual(db.execute("SELECT count(*) FROM backup_conflict WHERE json_extract(observation,'$.reason')='cleanup_recovery'").fetchone()[0], 0)

            # Stale run must fail cleanly without recording the gate as completed.
            self.assertFalse(c.select_action(db, 'primary', task, t2, 'stale-run', 'acknowledge-recovery'))
            self.assertIsNone(db.execute(
                'SELECT 1 FROM cleanup_completed_gate WHERE (task,account,destination,gate)=(?,?,?,?)',
                (*scope, gate_partial)).fetchone())

            # acknowledge-recovery closes the cleanup ticket and records the gate as spent.
            self.assertFalse(c.select_action(db, 'primary', task, t2, 'prev', 'acknowledge-recovery'))
            self.assertTrue(c.select_action(db, 'primary', task, t2, make_cleanup().inv.run, 'acknowledge-recovery'))
            self.assertEqual(db.execute('SELECT archived, decision FROM backup_conflict WHERE id=?', (t2,)).fetchone(),
                             (1, 'changed'))
            self.assertIsNotNone(db.execute(
                'SELECT 1 FROM cleanup_completed_gate WHERE (task,account,destination,gate)=(?,?,?,?)',
                (*scope, gate_partial)).fetchone())


class ConflictRetentionTests(unittest.TestCase):
    def test_prune_only_terminal_history_and_keep_current_evidence(self):
        import sqlite3, time
        from app import backup_conflicts as c
        with sqlite3.connect(':memory:',isolation_level=None) as db:
            c.init(db)
            for key,decision,run in [(1,'verified','old'),(2,'saved','active'),(3,'retry','old'),
                                     (4,'keep','old'),(5,'open','old'),(6,'verify','old'),
                                     (7,'changed','new'),(8,'verified','old')]:
                db.execute("INSERT INTO backup_conflict(id,task,account,destination,observation,last_run,decision,finished_at) VALUES(?, 'primary','a','d',?,?,?,?)",
                           (key,str(key),run,decision,int(time.time()) if key==7 else 1))
            db.execute("INSERT INTO inventory_reference VALUES('primary','a','d','{}','p','[]',1,'old')")
            assert c.prune_history(db,1,active_run='active')==1
            assert db.execute("SELECT id,archived FROM backup_conflict ORDER BY id").fetchall()==[
                (2,0),(3,0),(4,0),(5,0),(6,0),(7,0),(8,1)]
            assert db.execute("SELECT verified FROM inventory_reference").fetchone()==(1,)

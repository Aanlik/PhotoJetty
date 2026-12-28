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

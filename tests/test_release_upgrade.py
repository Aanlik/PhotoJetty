import sqlite3
import tempfile
import unittest
from pathlib import Path

from app.upgrade import snapshot_before_upgrade
from deploy.build_version import stamp


class ReleaseTests(unittest.TestCase):
    def test_upgrade_snapshot_is_stable_and_private(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            task=root/'config.toml'
            task.write_text('videos = true')
            with sqlite3.connect(root/'runtime.db') as db:
                db.execute('CREATE TABLE runs(id INTEGER PRIMARY KEY)')
                db.execute('INSERT INTO runs VALUES(1)')
            snapshot_before_upgrade(root)
            saved=root/'before-asset-index-v1'
            task.write_text('videos = false')
            snapshot_before_upgrade(root)
            self.assertEqual((saved/'config.toml').read_text(),'videos = true')
            self.assertEqual((saved/'runtime.db').stat().st_mode & 0o777,0o600)
            with sqlite3.connect(saved/'runtime.db') as db:
                self.assertEqual(db.execute('SELECT * FROM runs').fetchall(),[(1,)])

    def test_version_only_written_to_staged_module(self):
        with tempfile.TemporaryDirectory() as tmp:
            module=Path(tmp)/'deployment.py'
            module.write_text("NATIVE_HOST = False\nAPP_VERSION = '1.4.3'\n")
            stamp(module,'9.8.7')
            self.assertIn("APP_VERSION = '9.8.7'",module.read_text())
            with self.assertRaises(ValueError):
                stamp(module,'9.8')

class BackupObservationTests(unittest.TestCase):
    def test_unattended_escalation_and_single_recovery(self):
        from app.notices import Notices
        from types import SimpleNamespace
        sent = []
        clock = SimpleNamespace(now=100)
        notices = Notices(':memory:',clock,lambda msg: sent.append(msg) or 'sent',enabled=True,
                          subscriptions=['incomplete','recovered'])
        self.addCleanup(notices.close)
        scope = 'account:primary:backup'
        for detail in ('incomplete','incomplete','many_incomplete','many_incomplete'):
            notices.incomplete(scope,'账号','任务','backup',clock.now,detail=detail)
        self.assertEqual(len(sent),2)
        notices.resolve_engine_faults(scope)
        notices.resolve_engine_faults(scope)
        self.assertEqual([m.kind for m in sent],['incomplete','incomplete','recovered'])

    def test_failed_and_sample_do_not_refresh_last_verified(self):
        from app.config import Task
        from app.runner import Runner,Job
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as tmp:
            clock=SimpleNamespace(now=100)
            r=Runner(Path(tmp),None,None,schedule_clock=clock)
            task=Task.parse(dict(folder='Photos',email='demo@example.invalid',region='com',videos=True))
            try:
                for action,status,at in [('backup','completed',100),('sample','completed',200),('backup','incomplete',300)]:
                    clock.now=at
                    job=Job(action,task.email,'primary',task.region)
                    from app.backup_scope import coverage
                    job.coverage=coverage(task,[None,1,2])
                    r.log.start(job,task.identity)
                    job.engine_summary={'listing_complete':status=='completed','assets_failed':0}
                    r._finish(task,job,status,None)
                self.assertEqual([row[0] for row in r.db.execute('SELECT at FROM backup_verified')],[100])
            finally:
                r.close()

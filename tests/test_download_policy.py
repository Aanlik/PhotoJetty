import unittest
from pathlib import Path

from app.cli_policy import validate_argv
from app.config import Task
from app.engine import command


class DownloadPolicyTests(unittest.TestCase):
    def test_mixed_jobs_are_not_silently_converted(self):
        for options in (dict(auto_delete=True), dict(delete_after_download=True),
                        dict(prune_orphans=True), dict(keep_icloud_recent_days=1),
                        dict(delete_list='delete.txt')):
            with self.subTest(options=options):
                task = Task.parse(dict(email='example@example.com', region='com', videos=True,
                                       folder='Photos', advanced=options))
                with self.assertRaisesRegex(ValueError, '仅下载'):
                    command(task, 'backup', Path('/tmp/session'))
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

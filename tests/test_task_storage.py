"""Regression cases for mounted destinations, legacy isolation and independent maintenance."""
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.admin import Admin
from app.config import Config, Task, quarantine_problem
from app.main import create
from app.scheduler import ScheduledTask, check_destination
from app.volume import DIR, ManagedTarget, TargetFault


def data(folder='Photos', **kw):
    return dict(email='me@example.com', region='com', videos=True, folder=folder, **kw)


class TargetTests(unittest.TestCase):
    def test_quarantine_not_live_inventory_and_symlinks_still_rejected(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = root/'.icloudpd-pruned/20261228T120000Z-abc/2026/12/28'
            old.mkdir(parents=True)
            (old/'missing.partial').touch()
            (root/'photo.jpg').write_bytes(b'img')
            fd = os.open(root, DIR)
            try:
                inspect = lambda: ManagedTarget(fd, lambda: None).inspect(lambda: None)
                self.assertEqual(inspect(), (1, False))
                (old/'link').symlink_to(root)
                with self.assertRaises(TargetFault):
                    inspect()
                (old/'link').unlink()
                (root/'arbitrary/1/2/3/4').mkdir(parents=True)
                with self.assertRaises(TargetFault):
                    inspect()
            finally:
                os.close(fd)

    def test_bind_aliases_across_namespaces(self):
        from app.destinations import Destinations
        with TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            registry = Destinations(root, SimpleNamespace(root=root/'mount-a'))
            rid = 'ext-aaaaaaaaaaaa'
            registry.roots[rid] = (root/'mount-b',Path('/also-mounted'))
            registry.mounts = [(root/'mount-a','1:2',Path('/vault')),
                               (root/'mount-b','1:2',Path('/vault/Photos'))]
            own = Task.parse(data('Photos'))
            for folder in ('.','Child'):
                other = Task.parse(data(folder,archive_root=rid))
                self.assertIsNotNone(registry.overlap(own,other))
                self.assertIsNotNone(registry.overlap(other,own))
            self.assertIsNone(registry.overlap(Task.parse(data('Home')),other))

    def test_legacy_settings_stay_readable_but_explain_conflicting_fields(self):
        base = dict(prune_orphans=True, library='SharedSync')
        for field, opts in [('library', dict(library='PrimarySync')),
                            ('video_directory', dict(video_directory='Video')),
                            ('folder_structure', dict(prune_orphans_adopt_existing=True)),
                            ('align_raw', dict(prune_orphans_adopt_existing=True, folder_structure='none', align_raw='alternative'))]:
            self.assertIn(field, quarantine_problem(Task.parse(data(advanced=base | opts))))
        self.assertIsNone(quarantine_problem(Task.parse(data(advanced=base | dict(
            prune_orphans_adopt_existing=True, folder_structure='none')))))

    def test_alias_targets_block_preview_save_and_run_then_allow_disjoint(self):
        with TemporaryDirectory() as tmp:
            state = Path(tmp)/'state'
            state.mkdir()
            archive = Path(tmp)/'archive'
            child = archive/'Photos'
            child.mkdir(parents=True)
            rid = 'ext-aaaaaaaaaaaa'
            vol = SimpleNamespace(root=archive, token=b'a'*32, check=lambda: None)
            mounts = [dict(id=rid, host_path=str(child), container_path=str(child), label='child')]
            primary = Config(state/'config.toml', ScheduledTask)
            primary.save(data(display_name='Primary photos', folder='Original', advanced={'video_directory':'Photos'}), 'new')
            Admin(state).initialize('test-password-123')
            with patch('app.destinations.load_mounts', return_value=mounts):
                app = create(state, vol, engine=lambda *args: None, manual=True, allow_http=True)
                with TestClient(app, base_url='http://localhost') as client:
                    def post(op, payload):
                        return client.post('/api/'+op, json=payload, headers={'Origin':'http://localhost','X-PhotoJetty':'1'})
                    self.assertEqual(post('login', {'password':'test-password-123'}).status_code, 200)
                    new = data('Year', archive_root=rid)
                    payload = dict(task=new, schedule={'mode':'manual'}, version=primary.read().version)
                    prev = post('preview', {k:v for k,v in payload.items() if k!='version'} | {'intent':'add'})
                    self.assertEqual(prev.status_code, 200, prev.text)
                    self.assertIn('Primary photos', prev.json()['destinationConflict'])
                    self.assertEqual(post('task-add', payload).status_code, 409)
                    # Simulate an old or externally edited task. Neither manual nor scheduled may run.
                    peer = Config(state/('task-'+'b'*32+'.toml'), ScheduledTask)
                    peer.save(new, 'new')
                    with self.assertRaises(BlockingIOError):
                        check_destination(state, 'primary', primary.read().task, vol)
                    run = post('manual', {'version':primary.read().version,'folder':'Original'})
                    self.assertEqual(run.status_code, 409)
                    self.assertIn('重叠',run.json()['detail'])
                    peer.save(data('Elsewhere'), peer.read().version)
                    check_destination(state, 'primary', primary.read().task, vol)
                    for op in ('preview','save'):
                        legacy = data(advanced={'prune_orphans':True})
                        payload = dict(task=legacy, schedule={'mode':'manual'})
                        if op=='save':
                            payload['version']=primary.read().version
                        res = post(op,payload)
                        self.assertEqual(res.status_code,422, res.text)
                        self.assertIn('library',res.json()['detail'])

    def test_disabled_dispatch_still_prunes_closed_not_open_notices(self):
        with TemporaryDirectory() as tmp, patch('app.main.HISTORY_MAINTENANCE_SECONDS', .03):
            state=Path(tmp)
            vol=SimpleNamespace(root=state, token=b'x'*32, check=lambda: None)
            app=create(state,vol,engine=lambda *a: self.fail('unexpected dispatch'),enable_scheduler=False)
            with TestClient(app), sqlite3.connect(state/'notices.db',isolation_level=None) as db:
                for tag,closed in [('open',None),('closed',1)]:
                    db.execute("INSERT INTO notice(kind,scope,detail,occurred,closed,delivery) VALUES('storage','scope',?,0,?,'disabled')",(tag,closed))
                deadline=time.monotonic()+3
                while db.execute("SELECT 1 FROM notice WHERE detail='closed'").fetchone():
                    self.assertLess(time.monotonic(),deadline)
                    time.sleep(.02)
                self.assertIsNotNone(db.execute("SELECT 1 FROM notice WHERE detail='open'").fetchone())

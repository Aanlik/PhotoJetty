from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import sqlite3
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.admin import Admin
from app.config import Config
from app.main import create
from app.scheduler import ScheduledTask


class TaskDeleteTests(unittest.TestCase):
    def test_shared_task_and_last_account_removal(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, archive = root/'state', root/'archive'
            state.mkdir()
            (archive/'One').mkdir(parents=True)
            (archive/'Two').mkdir()
            photo = archive/'One/image.jpg'
            photo.write_bytes(b'photo')
            data = dict(email='me@example.com', region='com', videos=True)
            primary = Config(state/'config.toml', ScheduledTask)
            key = 'b'*32
            other = Config(state/f'task-{key}.toml', ScheduledTask)
            version = primary.save(dict(data, folder='One'), 'new').version
            other_version = other.save(dict(data, folder='Two'), 'new').version
            account = primary.read().task.identity
            generation = 'a'*24
            Admin(state).initialize('test-password-123')
            vol = SimpleNamespace(root=archive, token=b'a'*32, check=lambda: None)
            app = create(state, vol, engine=lambda *args: None, allow_http=True)
            headers = {'Origin':'http://localhost', 'X-PhotoJetty':'1'}
            with TestClient(app, base_url='http://localhost', headers=headers) as client:
                def delete(task, revision, scope):
                    return client.post('/api/task-delete', json=dict(
                        task_id=task, version=revision, scope=scope))
                self.assertEqual(delete('primary', version, 'task').status_code, 401)
                self.assertEqual(client.post('/api/login', json={'password':'test-password-123'}).status_code, 200)
                with sqlite3.connect(state/'runtime.db') as db:
                    db.execute('INSERT INTO sessions VALUES(?,?,?,0)', (account,generation,1))
                    db.execute("INSERT INTO discovery_cache VALUES(?,1,'{}')",(account,))
                (state/generation).mkdir()
                (state/generation/'cookie').write_text('fixture')
                self.assertEqual(delete('primary', 'stale', 'task').status_code, 409)
                self.assertEqual(delete('primary', version, 'account').status_code, 409)
                res = delete('primary', version, 'task')
                self.assertEqual(res.status_code, 200, res.text)
                self.assertIsNone(client.get('/api/state').json()['task'])
                self.assertTrue(client.get('/api/state').json()['others'][key]['linked'])
                self.assertTrue((state/generation/'cookie').exists())
                self.assertEqual(delete(key, other_version, 'task').status_code, 409)
                original = Path.unlink
                def fail_parked(path, *args, **kwargs):
                    if path.name.startswith('.deleted-'):
                        raise PermissionError()
                    return original(path, *args, **kwargs)
                with patch.object(Path, 'unlink', fail_parked):
                    res = delete(key, other_version, 'account')
                self.assertTrue(res.json()['cleanup_pending'])
                self.assertEqual(res.status_code, 200, res.text)
                self.assertEqual(client.get('/api/state').json()['others'], {})
                self.assertFalse((state/generation).exists())
                self.assertFalse(primary.path.exists())
                self.assertFalse(other.path.exists())
                self.assertEqual(photo.read_bytes(), b'photo')
                with sqlite3.connect(state/'runtime.db') as db:
                    self.assertIsNone(db.execute('SELECT id FROM sessions').fetchone())
                    self.assertIsNone(db.execute('SELECT account_id FROM discovery_cache').fetchone())

            parked, = state.glob('.deleted-*')
            uncertain = state/('.deleted-' + 'f'*32)
            uncertain.write_text('retain')
            with TestClient(create(state, vol, engine=lambda *args: None, allow_http=True)):
                self.assertFalse(parked.exists())
                self.assertTrue(uncertain.exists())

    def test_delete_primary_revokes_cleanup_approvals_before_recreate(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            state, archive = root/'state', root/'archive'
            state.mkdir()
            (archive/'One').mkdir(parents=True)
            data = dict(email='me@example.com', region='com', videos=True, folder='One')
            primary = Config(state/'config.toml', ScheduledTask)
            version = primary.save(data, 'new').version
            task = primary.read().task
            Admin(state).initialize('test-password-123')
            vol = SimpleNamespace(root=archive, token=b'a'*32, check=lambda: None)
            app = create(state, vol, engine=lambda *args: None, allow_http=True)
            headers = {'Origin':'http://localhost', 'X-PhotoJetty':'1'}
            with TestClient(app, base_url='http://localhost', headers=headers) as client:
                self.assertEqual(client.post('/api/login', json={'password':'test-password-123'}).status_code, 200)
                with sqlite3.connect(state/'runtime.db') as db:
                    db.executemany(
                        """INSERT INTO backup_conflict(task,account,destination,observation,last_run,decision,approval_stamp)
                           VALUES(?,?,?,?,?,?,?)""",
                        [
                            ('primary', task.identity, '["null","One",null]', '{"reason":"cleanup","path":"/a"}', 'r1', 'retry', None),
                            ('primary', task.identity, '["null","One",null]', '{"reason":"cleanup","path":"/b"}', 'r1', 'allow_delete', '["stamp"]'),
                        ],
                    )
                    db.commit()
                res = client.post('/api/task-delete', json=dict(task_id='primary', version=version, scope='account'))
                self.assertEqual(res.status_code, 200, res.text)
                with sqlite3.connect(state/'runtime.db') as db:
                    rows = db.execute("SELECT decision, approval_stamp FROM backup_conflict ORDER BY id").fetchall()
                self.assertEqual(rows, [('open', None), ('open', None)])

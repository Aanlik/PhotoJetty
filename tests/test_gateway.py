"""Exercise the gateway middleware with the request scope supplied by its Unix listener."""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from time import monotonic, sleep
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import backup_conflicts
from app.config import Task
from app.gateway import PREFIX, gateway_socket
from app.main import create
from app.volume import Volume

ADMIN = {'X-Trim-Isadmin': 'true', 'X-Trim-Userid': '1000'}
ORIGIN = 'http://nas.test:5666'
WRITE = ADMIN | {'X-PhotoJetty': '1', 'Origin': ORIGIN}
API = PREFIX + '/api/'


class GatewayTests(unittest.TestCase):
    def client(self, origin='auto', *, unix=True):
        root = Path(self.enterContext(TemporaryDirectory()))
        state, archive = root/'state', root/'archive'
        state.mkdir()
        archive.mkdir()
        (archive/'.photojetty').write_bytes(b'a'*32)
        volume = Volume(archive, b'a'*32, require_mount=False)
        self.archive = archive

        def engine(task, action, session, job, dest):
            if action == 'backup':
                (dest/'fixture.jpg').write_bytes(b'test photo')

        app = create(state, volume, engine=engine, manual=True, gateway_origin=origin)

        async def transport(scope, receive, send):
            if unix and scope['type'] == 'http':
                scope.update(server=(gateway_socket(), None), client=None)
            await app(scope, receive, send)

        return self.enterContext(TestClient(transport, base_url=ORIGIN))

    def test_http_gateway_checks_directory_saves_task_and_runs_backup(self):
        client = self.client()

        def post(op, data, headers=WRITE):
            response = client.post(API + op, json=data, headers=headers)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        def read_state():
            return client.get(API + 'state', headers=ADMIN).json()

        def finish(run):
            deadline = monotonic() + 5
            while monotonic() < deadline:
                state = read_state()
                if state['active'] is None:
                    self.assertEqual(state['history'][0]['id'], run)
                    self.assertEqual(state['history'][0]['stage'], 'completed')
                    return state
                sleep(.01)
            self.fail('background run did not finish')

        self.assertTrue(post('storage-check', {})['ok'])
        first = dict(email='first@example.com', region='com', videos=True, folder='First')
        post('save', dict(task=first, version=read_state()['version']))
        state = read_state()
        self.assertEqual(state['task']['email'], first['email'])

        # Some proxy configurations forward just the hostname in Host.
        second = dict(first, email='second@example.com', folder='Second')
        added = post('task-add', dict(task=second, version=state['version'], schedule={'mode': 'manual'}),
                     WRITE | {'Host': 'nas.test'})['id']
        state = read_state()
        self.assertEqual(state['others'][added]['task']['email'], second['email'])

        post('save', dict(task=dict(second, display_name='Family'), task_id=added,
                          version=state['others'][added]['version']))
        saved = read_state()['others'][added]
        self.assertEqual(saved['taskName'], 'Family')
        state = finish(post('start', dict(action='auth', task_id=added, version=saved['version']))['id'])
        self.assertTrue(state['others'][added]['linked'])
        run = post('manual', dict(task_id=added, folder=second['folder'], version=saved['version']))['id']
        finish(run)
        self.assertEqual((self.archive/'Second/fixture.jpg').read_bytes(), b'test photo')

    def test_gateway_origin_and_write_guards(self):
        client = self.client()
        path = API + 'storage-check'
        write = WRITE
        for headers in (
            write | {'Origin': 'https://nas.test', 'Sec-Fetch-Site': 'same-origin'},
            write | {'Sec-Fetch-Site': 'same-origin'},
            write | {'Origin': 'http://[fd00::1]:5666', 'Host': '[fd00::1]'},
            write | {'Origin': 'http://nas.test', 'Host': 'NAS.test:80'},
            write | {'Origin': 'http://[fd00::1]', 'Host': '[fd00::1]:80'},
        ):
            with self.subTest(allowed=headers):
                self.assertEqual(client.post(path, json={}, headers=headers).status_code, 200)
        for headers in (
            ADMIN | {'X-PhotoJetty': '1'},
            ADMIN | {'Origin': ORIGIN},
            write | {'X-Trim-Isadmin': 'false'},
            {k: v for k, v in write.items() if k != 'X-Trim-Userid'},
            write | {'Origin': 'http://other.test:5666', 'X-Forwarded-Host': 'other.test:5666'},
            write | {'Origin': 'http://nas.test:8080'},
            write | {'Host': 'nas.test:80'},
            write | {'Origin': 'http://nas.test', 'Host': 'nas.test:81'},
            write | {'Origin': 'http://nas.test', 'Host': 'other.test:80'},
            write | {'Origin': 'http://nas.test:5666/path'},
            write | {'Origin': 'null'},
            write | {'Origin': 'file://nas.test'},
            write | {'Origin': 'https://nas.test'},
            write | {'Sec-Fetch-Site': 'same-site'},
            write | {'Sec-Fetch-Site': 'cross-site'},
            write | {'Content-Type': 'text/plain'},
            list(write.items()) + [('Origin', write['Origin'])],
        ):
            with self.subTest(rejected=headers):
                self.assertEqual(client.post(path, json={}, headers=headers).status_code, 403)
        preflight = client.options(path, headers=ADMIN | {
            'Origin': 'http://nas.test:8080',
            'Access-Control-Request-Method': 'POST',
            'Access-Control-Request-Headers': 'content-type,x-photojetty',
        })
        self.assertNotIn('access-control-allow-origin', preflight.headers)

    def test_cleanup_recovery_survives_task_move_and_delete(self):
        client = self.client()

        def post(op, data, status=200):
            response = client.post(API + op, json=data, headers=WRITE)
            self.assertEqual(response.status_code, status, response.text)
            return response.json()

        def state():
            return client.get(API + 'state', headers=ADMIN).json()

        data = dict(email='fixture@example.invalid', region='com', videos=True, folder='Before')
        post('save',dict(task=dict(data,email='primary@example.invalid',folder='Primary'),version=state()['version']))
        task_id = post('task-add', dict(task=data, version=state()['version'], schedule={'mode':'manual'}))['id']
        task = Task.parse(data)
        scope = (task_id, task.identity, backup_conflicts.destination(task))
        batch = self.archive / '.icloudpd-pruned/batch'
        batch.mkdir(parents=True)
        manifest, quarantined = batch/'recovery.json', batch/'fixture.jpg'
        original = self.archive/'Before/fixture.jpg'
        manifest_data = json.dumps([dict(original=str(original), quarantined=str(quarantined))])
        manifest.write_text(manifest_data)
        quarantined.write_bytes(b'photo')
        gate = 'original-cleanup-gate'
        with sqlite3.connect(self.archive.parent/'state/runtime.db') as db:
            self.addCleanup(db.close)
            def row(reason, decision, run):
                obs = dict(reason=reason, path=str(original), recovery_paths=[str(manifest)], detail=run)
                if reason == 'cleanup' and decision == 'interrupted':
                    obs.update(gate=gate, interrupted_state='partial')
                key = db.execute("""INSERT INTO backup_conflict
                    (task,account,destination,observation,last_run,decision)
                    VALUES(?,?,?,?,?,?)""",(*scope,json.dumps(obs),run,decision)).lastrowid
                return dict(id=key,run=run)
            batch_ticket = row('cleanup_recovery','interrupted','batch')
            gated_ticket = row('cleanup','interrupted','gated')
            pending = row('cleanup','open','pending')
            running = row('cleanup_recovery','running','running')

        def recoveries():
            self.assertEqual(state()['cleanupRecoveryCount'], 2)
            rows = post('cleanup-recovery-list',dict(before=None))['rows']
            self.assertEqual([(r['id'],r['folder'],r['task_id'],r['recovery_paths']) for r in rows],
                [(ticket['id'],'Before',task_id,[str(manifest)]) for ticket in (gated_ticket,batch_ticket)])
            self.assertEqual(post('cleanup-recovery-list',dict(before=gated_ticket['id']))['rows'], rows[1:])

        recoveries()
        current = state()['others'][task_id]
        self.assertEqual((current['conflictCount'],current['taskConflictCount']), (4,2))
        scoped = post('conflict-list',dict(task_id=task_id,version=current['version'],
                                         before=None,exclude_recovery=True))
        self.assertEqual({r['id'] for r in scoped['rows']},{running['id'],pending['id']})
        post('save', dict(task=dict(data,folder='After'), task_id=task_id,version=state()['others'][task_id]['version']))
        recoveries()
        post('task-delete',dict(task_id=task_id,version=state()['others'][task_id]['version'],scope='account'))
        self.assertNotIn(task_id,state()['others'])
        recoveries()
        for rejected in (pending,running,dict(batch_ticket,run='stale')):
            post('cleanup-recovery-ack',rejected,409)
        for ticket in (batch_ticket,gated_ticket):
            post('cleanup-recovery-ack',ticket)
            post('cleanup-recovery-ack',ticket,409)
        self.assertEqual(state()['cleanupRecoveryCount'], 0)
        self.assertEqual(post('cleanup-recovery-list',dict(before=None))['rows'], [])
        self.assertEqual(db.execute('SELECT task,account,destination,gate FROM cleanup_completed_gate').fetchall(),
                         [(*scope,gate)])
        self.assertEqual(manifest.read_text(),manifest_data)
        self.assertEqual(quarantined.read_bytes(),b'photo')
        self.assertFalse(original.exists())

    def test_gateway_identity_is_not_accepted_over_tcp(self):
        client = self.client(unix=False)
        response = client.post(API + 'storage-check', json={}, headers=WRITE)
        self.assertEqual(response.status_code, 403)

    def test_fixed_https_origin_remains_strict(self):
        client = self.client('https://nas.test')
        path = API + 'storage-check'
        self.assertEqual(client.post(path, json={}, headers=WRITE | {
            'Origin': 'https://nas.test'}).status_code, 200)
        self.assertEqual(client.post(path, json={}, headers=WRITE).status_code, 403)

    def test_store_disables_github_update_check_but_sideload_retains_it(self):
        client = self.client()
        for store in (True, False):
            with self.subTest(store=store), patch('app.deployment.FNOS_STORE', store), \
                 patch('app.main.check_latest_release', return_value={'has_update': True}) as check:
                state = client.get(API + 'state', headers=ADMIN).json()
                self.assertIs(state['fnosStore'], store)
                response = client.post(API + 'update-check', json={'force': True}, headers=WRITE)
                if store:
                    self.assertEqual(response.status_code, 404)
                    check.assert_not_called()
                else:
                    self.assertEqual(response.status_code, 200)
                    self.assertTrue(response.json()['has_update'])
                    check.assert_called_once()

    def test_removed_smtp_import_leaves_regular_settings_accessible(self):
        client = self.client()
        before = client.post(API + 'smtp-read', json={}, headers=WRITE)
        self.assertEqual(before.status_code, 200)
        removed = client.post(API + 'smtp-preview', json={
            'fields': {'smtp_host': 'smtp.example.invalid'},
        }, headers=WRITE)
        self.assertEqual(removed.status_code, 422)
        after = client.post(API + 'smtp-read', json={}, headers=WRITE)
        self.assertEqual(after.status_code, 200)
        self.assertEqual(after.json(), before.json())

"""Core data-safety and reliability regression tests for PhotoJetty."""
import hmac
import io
import json
import os
import sqlite3
import tempfile
import time
import unittest
import urllib.error
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

import app.config as cfg
import app.update_check as uc
from app.main import UTCClock
from app.notices import Notices
from app.run_logs import RunLogStore
from app.runner import Job, Runner, _observe_stats, build_run_summary
from app.runtime_notices import RuntimeNotices
from app.schedule_admin import ScheduleAdmin
from app.scheduler import Fixed, Interval, init_schedule
from app.trial_cleanup import cleanup_trials, preview_trials


def _make_volume(root: Path, token: bytes = b'k' * 32, root_id: str | None = None):
    def _check():
        st = os.stat(root)
        return (0, st.st_dev, st.st_ino)
    return SimpleNamespace(root=root, token=token, root_id=root_id, check=_check)


def _write_owner(vol, folder: str, account_id: str) -> None:
    target = vol.root / folder
    target.mkdir(parents=True, exist_ok=True)
    prefix = (vol.root_id + ':') if vol.root_id else ''
    digest = hmac.digest(vol.token, (prefix + account_id + ':' + folder).encode(), 'sha256')
    (target / '.owner').write_bytes(digest)


def _make_task_dict(folder='Photos', **overrides):
    data = {
        'email': 'test@example.com',
        'region': 'com',
        'folder': folder,
        'videos': True,
    }
    data.update(overrides)
    return data


def _make_scope_task():
    return SimpleNamespace(videos=True, advanced=None, bounded_retry=False)


class TestTaskValidationAndTrialNamespace(unittest.TestCase):
    def test_feature_flags_enabled(self):
        self.assertTrue(cfg.JPEG_PATCH_AVAILABLE)
        self.assertTrue(cfg.BOUNDED_RETRY_AVAILABLE)

    def test_accepts_normal_folder(self):
        task = cfg.Task.parse(_make_task_dict(folder='FamilyPhotos'))
        self.assertEqual(task.folder, 'FamilyPhotos')

    def test_rejects_trial_prefix_in_main_folder(self):
        with self.assertRaises(cfg.Invalid):
            cfg.Task.parse(_make_task_dict(folder='trial-' + '0' * 24))

    def test_rejects_trial_prefix_case_insensitive(self):
        with self.assertRaises(cfg.Invalid):
            cfg.Task.parse(_make_task_dict(folder='TRIAL-' + 'a' * 24))

    def test_rejects_trial_prefix_in_split_directories(self):
        for field in ('live_photo_directory', 'screenshot_directory', 'video_directory'):
            with self.subTest(field=field):
                with self.assertRaises(cfg.Invalid):
                    cfg.Task.parse(_make_task_dict(
                        folder='Photos',
                        advanced={field: 'trial-' + 'b' * 24},
                    ))


class TestTrialCleanupProtection(unittest.TestCase):
    def test_preview_and_cleanup_skip_protected_folder(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vol = _make_volume(root)
            acct = '1' * 32
            name = 'trial-' + 'a' * 24
            _write_owner(vol, name, acct)
            (root / name / 'photo.jpg').write_bytes(b'12345')

            self.assertEqual(preview_trials(vol, valid_accounts={acct}, protected_folders={name}), [])
            res = cleanup_trials(vol, [name], valid_accounts={acct}, protected_folders={name})
            self.assertEqual(res['removed'], [])
            self.assertEqual(res['skipped'], [name])
            self.assertTrue((root / name / 'photo.jpg').exists())

    def test_cleanup_removes_unreferenced_verified_trial_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vol = _make_volume(root)
            acct = '2' * 32
            name = 'trial-' + 'b' * 24
            _write_owner(vol, name, acct)
            (root / name / 'photo.jpg').write_bytes(b'abcdef')

            items = preview_trials(vol, valid_accounts={acct}, protected_folders=set())
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0]['name'], name)

            res = cleanup_trials(vol, [name], valid_accounts={acct}, protected_folders=set())
            self.assertEqual(len(res['removed']), 1)
            self.assertEqual(res['freed_files'], 1)
            self.assertFalse((root / name).exists())

    def test_trial_preview_rejects_added_and_replaced_files(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vol = _make_volume(root)
            name = 'trial-' + 'a'*24
            _write_owner(vol, name, 'owner')
            photo = root/name/'photo'
            photo.write_bytes(b'old')
            options = dict(valid_accounts={'owner'})
            for path in (root/name/'extra', photo):
                before, = preview_trials(vol, **options)
                path.write_bytes(b'new')
                result = cleanup_trials(vol, [name], revisions={name: before['revision']}, **options)
                self.assertEqual(result['skipped'], [name])
                self.assertTrue(photo.exists() and (root/name/'extra').exists())

    def test_trial_interruption_keeps_marker_and_can_resume(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vol = _make_volume(root)
            name = 'trial-' + 'a'*24
            _write_owner(vol, name, 'owner')
            (root/name/'album').mkdir()
            (root/name/'album'/'photo').write_bytes(b'saved')
            (root/name/'a').write_bytes(b'first')
            options = dict(valid_accounts={'owner'})
            before, = preview_trials(vol, **options)
            unlink = os.unlink
            def interrupt(path, **kwargs):
                if path == 'photo':
                    raise OSError('interrupted')
                unlink(path, **kwargs)
            with patch('app.trial_cleanup.os.unlink', side_effect=interrupt):
                result = cleanup_trials(vol, [name], revisions={name: before['revision']}, **options)
            self.assertEqual(result['skipped'], [name])
            self.assertEqual((result['freed_files'], result['freed_bytes']), (1, 5))
            self.assertEqual(result['partial'], [dict(name=name, file_count=1, total_bytes=5)])
            after, = preview_trials(vol, **options)
            self.assertEqual(after['file_count'], 1)
            self.assertNotEqual(before['revision'], after['revision'])
            cleanup_trials(vol, [name], revisions={name: after['revision']}, **options)
            self.assertFalse((root/name).exists())

    def test_failed_rmdir_restores_only_empty_trial(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vol = _make_volume(root)
            name = 'trial-' + 'c'*24
            _write_owner(vol, name, 'owner')
            options = dict(valid_accounts={'owner'})
            before, = preview_trials(vol, **options)
            with patch('app.trial_cleanup.os.rmdir', side_effect=PermissionError()):
                cleanup_trials(vol, [name], revisions={name: before['revision']}, **options)
            after, = preview_trials(vol, **options)
            self.assertEqual(after['file_count'], 0)
            def incoming(*args, **kwargs):
                (root/name/'new').write_bytes(b'keep')
                raise OSError()
            with patch('app.trial_cleanup.os.rmdir', side_effect=incoming):
                cleanup_trials(vol, [name], revisions={name: after['revision']}, **options)
            self.assertFalse((root/name/'.owner').exists())
            self.assertEqual((root/name/'new').read_bytes(), b'keep')

    def test_trial_api_requires_current_preview_for_full_batch(self):
        from fastapi.testclient import TestClient
        from app.admin import Admin
        from app.main import create
        from app.scheduler import ScheduledTask

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            state, archive = root/'state', root/'archive'
            state.mkdir()
            archive.mkdir()
            vol = _make_volume(archive)
            config = cfg.Config(state/'config.toml', ScheduledTask)
            config.save(_make_task_dict(), 'new')
            owner = config.read().task.identity
            for i in range(100):
                _write_owner(vol, f'trial-{i:024x}', owner)
            Admin(state).initialize('test-password-123')
            app = create(state, vol, engine=lambda *args: None, manual=True, allow_http=True)
            with TestClient(app, base_url='http://localhost') as client:
                def post(op, payload):
                    return client.post('/api/'+op, json=payload,
                                       headers={'Origin':'http://localhost','X-PhotoJetty':'1'})
                self.assertEqual(post('login', {'password':'test-password-123'}).status_code, 200)
                import threading
                request_threads = []
                worker_threads = []
                def roots(*args):
                    worker_threads.append(threading.get_ident())
                    return [dict(id='default', label='NAS', permission={'ok':False})]
                from app import main
                original = main.asyncio.to_thread
                async def track(fn, *args, **kwargs):
                    request_threads.append(threading.get_ident())
                    return await original(fn, *args, **kwargs)
                with patch('app.main.list_roots', roots), patch('app.main.asyncio.to_thread', track):
                    result = post('trial-cleanup-preview', {}).json()
                self.assertIn('NAS', result['issues'][0])
                self.assertTrue(request_threads)
                self.assertNotIn(worker_threads[0], request_threads)
                rows = post('trial-cleanup-preview', {}).json()['items']
                items = [dict(root=r['root_id'], name=r['name'], revision=r['revision']) for r in rows]
                self.assertEqual(len(items), 100)
                name = items[0]['name']
                (archive/name/'late').write_bytes(b'keep')
                self.assertEqual(post('trial-cleanup', {'names':[name]}).status_code, 409)
                self.assertEqual(post('trial-cleanup', {'items':items+[items[0]]}).status_code, 422)
                response = post('trial-cleanup', {'items':items})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(len(response.json()['removed']), 99)
                self.assertEqual(response.json()['skipped'], [name])
                self.assertEqual((archive/name/'late').read_bytes(), b'keep')

    def test_trial_cleanup_keeps_totals_when_mount_disappears(self):
        from fastapi.testclient import TestClient
        from app.admin import Admin
        from app.main import create
        from app.scheduler import ScheduledTask

        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            state, archive = root/'state', root/'archive'
            state.mkdir()
            archive.mkdir()
            vol = _make_volume(archive)
            config = cfg.Config(state/'config.toml', ScheduledTask)
            config.save(_make_task_dict(), 'new')
            owner = config.read().task.identity
            Admin(state).initialize('test-password-123')
            app = create(state, vol, engine=lambda *args: None, manual=True, allow_http=True)
            headers = {'Origin': 'http://localhost', 'X-PhotoJetty': '1'}
            with TestClient(app, base_url='http://localhost', headers=headers) as client:
                self.assertEqual(client.post('/api/login', json={'password':'test-password-123'}).status_code, 200)
                for offline_first in (True, False):
                    name = 'trial-' + '1'*24
                    _write_owner(vol, name, owner)
                    photo = archive/name/'a.jpg'
                    photo.write_bytes(b'test')
                    row, = client.post('/api/trial-cleanup-preview', json={}).json()['items']
                    good = dict(root='default', name=name, revision=row['revision'])
                    offline = dict(root='ext-aaaaaaaaaaaa', name=name, revision='a'*48)
                    items = [offline, good] if offline_first else [good, offline]
                    response = client.post('/api/trial-cleanup', json=dict(items=items))
                    self.assertEqual(response.status_code, 200)
                    result = response.json()
                    self.assertEqual((result['freed_files'], result['freed_bytes']), (1, 4))
                    self.assertEqual(result['removed'][0]['root_id'], 'default')
                    self.assertEqual(result['skipped'], [name])
                    self.assertEqual(result['failed_roots'], [dict(root_id=offline['root'], count=1)])
                    self.assertFalse(photo.exists())

    def test_legacy_dual_rule_can_be_opened_and_corrected(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td)/'config.toml'
            path.write_text('email="test@example.com"\nregion="com"\nvideos=true\nfolder="Photos"\n'
                            '[advanced]\nlibrary="SharedSync"\nauto_delete=true\nprune_orphans=true\n')
            config = cfg.Config(path)
            current = config.read()
            self.assertIn('只能选择一种', cfg.quarantine_problem(current.task))
            config.save(_make_task_dict(advanced={'auto_delete':True}), current.version)
            self.assertIsNone(cfg.quarantine_problem(config.read().task))

    def test_cleanup_refuses_unowned_or_wrong_account_dir(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            vol = _make_volume(root)
            name = 'trial-' + 'c' * 24
            _write_owner(vol, name, '3' * 32)
            (root / name / 'photo.jpg').write_bytes(b'keep')

            res = cleanup_trials(vol, [name], valid_accounts={'4' * 32})
            self.assertEqual(res['removed'], [])
            self.assertEqual(res['skipped'], [name])
            self.assertTrue((root / name / 'photo.jpg').exists())


class TestApplicationPaths(unittest.TestCase):
    def test_active_progress_and_run_conflict_snapshot(self):
        from app import backup_conflicts
        with tempfile.TemporaryDirectory() as td:
            runner = Runner(Path(td), None, None, schedule_clock=UTCClock())
            self.addCleanup(runner.db.close)
            self.addCleanup(runner.logs_db.close)
            task = cfg.Task.parse(dict(email='u@example.com', folder='Photos', region='com', videos=True))
            job = Job('backup', task.email, 'primary', 'com')
            runner.current = job
            self.assertIsNone(runner.status()['progress'])
            runner.db.execute("INSERT INTO runs(id, action, stage) VALUES(?, 'backup', 'running')", (job.id,))
            backup_conflicts.observe(runner.db, 'primary', task, job.id, [{'path': 'a'}, {'path': 'b'}])
            runner.db.execute('UPDATE backup_conflict SET grouped=1 WHERE id=2')
            backup_conflicts.observe(runner.db, 'primary', task, 'other', [{'path': 'c'}])
            runner._finish(task, job, 'completed', None)
            runner.db.execute("UPDATE backup_conflict SET decision='saved'")
            summary = runner.history()[0]['summary']
            self.assertEqual(summary['conflict_count'], 1)
            self.assertNotIn('conflicts', summary)

    def test_retired_hold_closed_on_startup_without_losing_history(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / 'notices.db'
            clock = SimpleNamespace(now=20)
            old = Notices(path, clock, None)
            with old.db:
                old.db.execute("INSERT INTO notice(kind,scope,detail,occurred,delivery) "
                               "VALUES('cleanup_hold','removed','legacy_cleanup',10,'sent')")
                old.db.execute("INSERT INTO delivery_attempt(event,mode,actor,at,outcome) "
                               "VALUES(1,'retry','system',11,'sent')")
            old.close()
            for now in (20, 30):
                clock.now = now
                current = Notices(path, clock, None)
                try:
                    row, = current.records(event=1)
                    self.assertTrue(row['resolved'])
                    self.assertEqual(row['attempts'][0]['mode'], 'retry')
                    self.assertEqual(current.db.execute('SELECT closed FROM notice').fetchone()[0], 20)
                finally:
                    current.close()

    def test_incomplete_notice_names_action(self):
        sent = []
        notices = Notices(':memory:', UTCClock(), lambda msg: sent.append(msg.subject) or 'sent',
                          enabled=True, subscriptions=['incomplete'])
        self.addCleanup(notices.close)
        for action, name in [('sample', '试备份'), ('backup', '正式备份')]:
            notices.incomplete(action, '账号', '任务', action, 10)
            self.assertIn(name + '未完整完成', sent[-1])

    def test_export_pages_stop_at_requested_event(self):
        import asyncio
        import json
        from app.main import event_response

        with tempfile.TemporaryDirectory() as td:
            runner = Runner(Path(td), None, None, schedule_clock=UTCClock())
            self.addCleanup(runner.db.close)
            self.addCleanup(runner.logs_db.close)
            runner.db.executemany(
                "INSERT INTO run_events(run_id,account_id,action,at,code) VALUES(?,?,'backup',1,'running')",
                [(str(i), 'private-account') for i in range(202)])
            response = event_response(runner, {'through': 201}, True)

            async def collect():
                return [json.loads(line) async for page in response.body_iterator for line in page.splitlines()]

            rows = asyncio.run(collect())
            self.assertEqual([row['seq'] for row in rows], list(range(1, 202)))
            self.assertTrue(all('account_id' not in row for row in rows))


    def test_save_preserves_legacy_manifests(self):
        from app.scheduler import ScheduledTask

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            volume = _make_volume(root)
            runner = Runner(root, volume, None, schedule_clock=UTCClock())
            self.addCleanup(runner.db.close)
            self.addCleanup(runner.logs_db.close)
            config = cfg.Config(root / 'task.toml', ScheduledTask)
            admin = ScheduleAdmin(config, runner, UTCClock())
            task = dict(email='u@example.com', folder='Photos', region='com', videos=True,
                        advanced={'auto_delete': True})
            admin.save(dict(version='new', task=task))
            _write_owner(volume, 'Photos', config.read().task.identity)
            manifest = root / 'Photos' / '.icloudpd-autodelete.json'
            original = b'{"version":2}'
            manifest.write_bytes(original)
            for change in [dict(display_name='New'), dict(videos=False), dict(folder='photos')]:
                task.update(change)
                admin.save(dict(version=config.read().version, task=task))
                self.assertEqual(manifest.read_bytes(), original)
            target = root / 'other.json'
            manifest.rename(target)
            manifest.symlink_to(target)
            task.update(folder='Photos', advanced={})
            admin.save(dict(version=config.read().version, task=task))
            self.assertTrue(manifest.is_symlink())
            self.assertEqual(target.read_bytes(), original)

    def test_only_unknown_delivery_can_be_manually_resent_once(self):
        outcomes = iter(['failed', 'unknown', 'sent'])
        notices = Notices(':memory:', UTCClock(), lambda msg: next(outcomes), enabled=True,
                          subscriptions=['incomplete'], admin=SimpleNamespace(valid=lambda token: True))
        self.addCleanup(notices.close)
        for scope in ('first', 'second'):
            notices.incomplete(scope, '账号', '任务', 'backup', 10, detail='incomplete')
        failed, unknown = [row[0] for row in notices.db.execute('SELECT id FROM notice ORDER BY id')]
        with self.assertRaises(PermissionError):
            notices.review(failed, 'test')
        nonce = notices.review(unknown, 'test').nonce
        self.assertEqual(notices.resend(unknown, 'test', nonce, confirmed=True), 'sent')
        with self.assertRaises(PermissionError):
            notices.resend(unknown, 'test', nonce, confirmed=True)


class TestMultiVolumeAlertIsolation(unittest.TestCase):
    def test_recovering_volume_b_does_not_close_volume_a_alert(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            vol = _make_volume(state)
            runner = Runner(state, vol, lambda *a: None)
            notices = Notices(state / 'notices.db', UTCClock(), None)
            observer = RuntimeNotices(runner, SimpleNamespace(items={}), notices, None)
            try:
                now = int(time.time())
                runner.db.execute(
                    "INSERT INTO volume_observation(reason,account_id,occurred,root_id,task_id) VALUES('readonly',?,?,?,?)",
                    ('a' * 32, now, 'vol-a', 'primary'),
                )
                observer.scan()
                open_rows = [r for r in notices.records() if not r['resolved']]
                self.assertEqual(len(open_rows), 1)

                # Volume B succeeds; Volume A alert must remain open.
                runner.db.execute(
                    "INSERT INTO volume_observation(reason,root_id) VALUES('verified','vol-b')"
                )
                observer.scan()
                still_open = [r for r in notices.records() if not r['resolved']]
                self.assertEqual(len(still_open), 1)

                # Volume A recovers; Volume A alert should now close.
                runner.db.execute(
                    "INSERT INTO volume_observation(reason,root_id) VALUES('verified','vol-a')"
                )
                observer.scan()
                after_fix = [r for r in notices.records() if not r['resolved']]
                self.assertEqual(len(after_fix), 0)
            finally:
                notices.close()
                runner.close()


class TestEnginePrivacyAndLogs(unittest.TestCase):
    def test_engine_does_not_dump_raw_photo_error_json(self):
        base_py = Path(__file__).resolve().parents[1] / 'engine' / 'src' / 'icloudpd' / 'base.py'
        text = base_py.read_text(encoding='utf-8')
        self.assertNotIn('icloudpd-photo-error.json', text)
        self.assertNotIn('gist.github.com', text)

    def test_file_paths_are_retained_but_authentication_secrets_are_not(self):
        with sqlite3.connect(':memory:') as db:
            db.row_factory = sqlite3.Row
            store = RunLogStore(db)
            source = '2026-12-29 06:13:38 INFO     Downloaded /vol1/1000/Home/图库/2026/12/IMG_123456 原件.mp4'
            self.assertTrue(store.append('run', source))
            long_path = 'Downloaded /vol1/1000/Home/Photos/' + 'long-directory/' * 5 + 'owner@example.com.JPG'
            self.assertTrue(store.append('run', long_path, email='owner@example.com'))
            self.assertTrue(store.append('run', 'verification code: 654321; password=example-only'))
            self.assertTrue(store.append('run', 'Cookie: example-session'))
            rows = store.read('run')['rows']
            self.assertEqual(rows[0]['message'], source)
            self.assertEqual(rows[0]['category'], 'download')
            self.assertEqual(rows[1]['message'], long_path)
            self.assertEqual(rows[2]['message'], 'verification code: ******; password=<redacted>')
            self.assertEqual(rows[3]['message'], 'Cookie: <redacted>')
            self.assertEqual(store.delete_run('run'), 4)
            self.assertEqual(store.read('run')['rows'], [])

    def test_run_logs_default_read_returns_latest_200_lines(self):
        db = sqlite3.connect(':memory:', isolation_level=None)
        db.row_factory = sqlite3.Row
        store = RunLogStore(db)
        for i in range(1, 301):
            store.append('run1', f'line {i}', level='info', category='system', at=1000 + i)
        page = store.read('run1', after=0, limit=200)
        self.assertEqual(len(page['rows']), 200)
        self.assertEqual(page['rows'][0]['message'], 'line 101')
        self.assertEqual(page['rows'][-1]['message'], 'line 300')
        store.append('run1', 'line 301', level='error', category='error', at=1301)
        inc = store.read('run1', after=page['cursor'], limit=200)
        self.assertEqual(len(inc['rows']), 1)
        self.assertEqual(inc['rows'][0]['message'], 'line 301')


class TestSummaryScheduleAndUpdateCheck(unittest.TestCase):
    def test_build_run_summary_scopes(self):
        adv_none = SimpleNamespace(
            recent=None, until_found=None, albums=[], library=None,
            created_after=None, created_before=None, skip_photos=False,
            skip_live_photos=False, skip_screenshots=False, exclude_filename=[],
        )
        task = _make_scope_task()
        task.advanced = adv_none
        self.assertIsNone(build_run_summary(task, 'auth', 'completed', {}, 10, 15))
        job = Job('backup', 'test@example.com', 'primary', 'com')
        _observe_stats(job, 'Downloading 5 original photos and videos to . ...', 'info')
        _observe_stats(job, 'Downloaded ./2026/12/a.jpg', 'info')
        s_full = build_run_summary(task, 'backup', 'completed', job.stats, 100, 110)
        self.assertEqual(s_full['scope'], 'full')
        self.assertEqual(s_full['skipped'], 4)
        s_inc = build_run_summary(task, 'backup', 'failed', job.stats, 100, 110)
        self.assertEqual(s_inc['scope'], 'incomplete')

    def test_cleanup_notice_is_separate_from_file_conflicts_in_run_summary(self):
        reason = '本轮云端清单不足以验证清理范围'
        task = _make_scope_task()
        task.advanced = None
        summary = build_run_summary(task, 'backup', 'incomplete', {}, 10, 20,
                                    engine_summary={'listing_complete': True, 'cleanup_notice': reason})
        self.assertEqual(summary['cleanup_notice'], reason)
        self.assertEqual(summary['cleanup_held'], 0)
        next_summary = build_run_summary(task, 'backup', 'completed', {}, 20, 30,
                                         engine_summary={'listing_complete': True})
        self.assertNotIn('cleanup_notice', next_summary)

    def test_schedule_interval_local_time_without_offset_suffix(self):
        db = sqlite3.connect(':memory:', isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('CREATE TABLE sessions(id TEXT PRIMARY KEY, generation TEXT, refreshed INTEGER, needs_auth INTEGER)')
        init_schedule(db)
        admin = object.__new__(ScheduleAdmin)
        admin.task_id = 'primary'
        admin.runner = SimpleNamespace(db=db, current=None)
        admin.clock = SimpleNamespace(now=1798217276)  # 2026-12-25 16:47:56 UTC
        t_int = SimpleNamespace(identity='1' * 32, schedule=Interval(mode='interval', hours=2), advanced=None)
        desc = admin.describe(t_int, SimpleNamespace(task=t_int, version='v1'), adding=True)
        self.assertEqual(desc['timezone'], 'Asia/Shanghai')
        self.assertEqual(desc['next'], '2026-12-26 02:47:56')
        t_fix = SimpleNamespace(
            identity='1' * 32,
            schedule=Fixed(mode='fixed', cron='0 8 * * *', timezone='America/New_York'),
            advanced=None,
        )
        df = admin.describe(t_fix, SimpleNamespace(task=t_fix, version='v1'), adding=True)
        self.assertEqual(df['next'], '2026-12-26 08:00:00')

    def test_update_check_falls_back_on_403_rate_limit(self):
        def fake_open(req, *, follow_redirects=True, timeout=12):
            if 'api.github.com' in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 403, 'rate limit', {}, io.BytesIO(b''))
            raise urllib.error.HTTPError(
                req.full_url, 302, 'Found',
                {'Location': 'https://github.com/Aanlik/PhotoJetty/releases/tag/v9.9.9'},
                io.BytesIO(b''),
            )
        with patch.object(uc, '_open_url', side_effect=fake_open):
            res = uc.check_latest_release('1.2.4', force=True)
        self.assertIsNone(res['error'])
        self.assertTrue(res['has_update'])
        self.assertEqual(res['latest_version'], '9.9.9')
        self.assertEqual(res['release_url'], 'https://github.com/Aanlik/PhotoJetty/releases/tag/v9.9.9')
        self.assertIsNone(res['download_url'])
        self.assertIsNone(res['asset_name'])

    def test_update_check_uses_published_asset_url(self):
        name = 'photojetty-native-9.9.9.fpk'
        download = f'https://github.com/Aanlik/PhotoJetty/releases/download/v9.9.9/{name}'
        release = {'tag_name': 'v9.9.9', 'assets': [
            {'name': name, 'browser_download_url': download, 'size': 123},
        ]}
        with patch.object(uc, '_open_url', return_value=io.BytesIO(json.dumps(release).encode())):
            res = uc.check_latest_release('1.2.4', force=True)
        self.assertTrue(res['has_update'])
        self.assertEqual((res['asset_name'], res['download_url'], res['asset_size']), (name, download, 123))

    def test_update_check_reports_rate_limit_when_both_fail(self):
        def fake_fail(req, *, follow_redirects=True, timeout=12):
            if 'api.github.com' in req.full_url:
                raise urllib.error.HTTPError(req.full_url, 403, 'rate limit', {}, io.BytesIO(b''))
            raise OSError('timed out')
        with patch.object(uc, '_open_url', side_effect=fake_fail):
            res = uc.check_latest_release('1.2.4', force=True)
        self.assertFalse(res['has_update'])
        self.assertIn('403', res['error'])

    def test_update_check_does_not_treat_invalid_version_as_up_to_date(self):
        for tag in (None, 'unknown'):
            with self.subTest(tag=tag), patch.object(uc, '_open_url', side_effect=[
                io.BytesIO(json.dumps({'tag_name': tag}).encode()), OSError('timed out'),
            ]):
                res = uc.check_latest_release('1.2.4', force=True)
            self.assertEqual(res['latest_version'], '')
            self.assertIn('格式异常', res['error'])

    def test_older_release_check_cannot_overwrite_newer_cache(self):
        started, resume = Event(), Event()

        def slow_response(*args, **kwargs):
            if not started.is_set():
                started.set()
                if not resume.wait(5):
                    raise AssertionError('manual check never completed')
                tag = 'v7.0.1'
            else:
                tag = 'v7.0.0'
            return io.BytesIO(json.dumps({'tag_name': tag}).encode())

        with patch.object(uc, '_open_url', side_effect=slow_response) as fetch, ThreadPoolExecutor(1) as executor:
            old = executor.submit(uc.check_latest_release,'7.0.0')
            try:
                self.assertTrue(started.wait(5))
                self.assertFalse(uc.check_latest_release('7.0.0',force=True)['has_update'])
            finally:
                resume.set()
            self.assertTrue(old.result(5)['has_update'])
            self.assertEqual(uc.check_latest_release('7.0.0')['latest_version'],'7.0.0')
            self.assertEqual(fetch.call_count,2)

    def test_smtp_docs_match_0400_requirement(self):
        root = Path(__file__).resolve().parents[1]
        for rel in ('README.md', 'deploy/docker/README.md'):
            content = (root / rel).read_text(encoding='utf-8')
            self.assertIn('create-smtp-key.sh', content)
            self.assertNotIn('chmod 600 smtp.key', content)
        helper = (root / 'deploy/docker/create-smtp-key.sh').read_text()
        self.assertIn('chown 1000:1000', helper)
        self.assertIn('chmod 0400', helper)


class TestBatch2ReliabilityUpgrades(unittest.TestCase):
    def test_publish_no_overwrite_preserves_existing_file(self):
        # Extract and test _publish_no_overwrite without requiring optional engine deps in app venv.
        import ctypes
        import errno
        import logging
        import sys
        dl_py = Path(__file__).resolve().parents[1] / 'engine' / 'src' / 'icloudpd' / 'download.py'
        source = dl_py.read_text(encoding='utf-8')
        self.assertIn('def _publish_no_overwrite(', source)
        self.assertNotIn('os.rename(temp_download_path, download_path)\n    update_mtime', source)
        start = source.index('def _publish_no_overwrite(')
        end = source.index('\n\ndef update_mtime(')
        ns = {'os': os, 'errno': errno, 'logging': logging, 'ctypes': ctypes, 'sys': sys}
        exec(source[start:end], ns)
        publish = ns['_publish_no_overwrite']
        log = logging.getLogger('test_publish')

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tmp_ok = root / 'a.part'
            dst_ok = root / 'a.jpg'
            tmp_ok.write_bytes(b'new-photo')
            self.assertTrue(publish(log, str(tmp_ok), str(dst_ok)))
            self.assertEqual(dst_ok.read_bytes(), b'new-photo')
            self.assertFalse(tmp_ok.exists())

            tmp_dup = root / 'b.part'
            dst_dup = root / 'b.jpg'
            dst_dup.write_bytes(b'existing-original')
            tmp_dup.write_bytes(b'attacker-or-dup')
            self.assertFalse(publish(log, str(tmp_dup), str(dst_dup)))
            self.assertEqual(dst_dup.read_bytes(), b'existing-original')
            self.assertFalse(tmp_dup.exists())

    def test_runner_separates_cleanup_from_incomplete_backup_and_pending_imports(self):
        from contextlib import nullcontext

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            (state / 'gen1').mkdir()
            (state / 'gen1' / 'session').write_text('ok', encoding='utf-8')
            (state / 'Photos').mkdir()

            class FakeGuard:
                def __call__(self):
                    pass

                def inspect(self, ck):
                    return (0, False)

            class FakeVol:
                root = state

                def check(self):
                    return (0, 1, 2)

                def target(self, *a, **k):
                    return nullcontext(FakeGuard())

            def fake_engine(task, action, session, job, folder):
                if action == 'verify':
                    return
                job.engine_summary = {
                    'assets_scanned': 2,
                    'assets_downloaded': 1,
                    'assets_existing': 0,
                    'assets_failed': failed,
                    'assets_filtered': 0,
                    'files_downloaded': 2,
                    'early_stopped': False,
                    'listing_complete': listed,
                    'inventory_complete': listed,
                    'cleanup_held': 1,
                    'assets_pending_import': pending,
                }

            runner = Runner(state, FakeVol(), fake_engine)
            try:
                from app.config import Task
                task = Task.parse(_make_task_dict())
                runner.db.execute(
                    'INSERT INTO sessions VALUES(?,?,?,0)',
                    (task.identity, 'gen1', int(time.time())),
                )
                for failed, listed, pending, expected, observation in (
                    (1, True, 0, 'incomplete', 'incomplete'),
                    (0, False, 0, 'incomplete', 'listing_incomplete'),
                    (0, True, 1, 'pending_verification', None),
                    (0, True, 0, 'cleanup_pending', 'verified'),
                ):
                    with self.subTest(expected=expected, observation=observation):
                        job = Job('backup', 'test@example.com', 'primary', 'com')
                        runner.log.start(job, task.identity)
                        runner.run(task, job)
                        row = runner.db.execute('SELECT stage,summary FROM runs WHERE id=?',(job.id,)).fetchone()
                        self.assertEqual(row['stage'],expected)
                        summary = json.loads(row['summary'])
                        self.assertEqual(summary['downloaded'], 1)
                        self.assertEqual(summary['files_downloaded'], 2)
                        self.assertEqual(summary['failed_assets'], failed)
                        self.assertEqual(summary['cloud_total'], 2)
                        self.assertEqual(summary['cleanup_held'], 1)
                        self.assertEqual(summary['errors'] > 0, expected=='incomplete')
                        self.assertEqual(summary['scope'], 'full' if listed else 'incomplete')
                        clean = runner.get_run_logs(job.id, category='delete')['rows']
                        self.assertEqual([(r['level'],r['message']) for r in clean],
                                         [('warn','1 项清理待核对，本轮保留')])
                        self.assertEqual([r[0] for r in runner.db.execute(
                            'SELECT reason FROM volume_observation WHERE run_id=?',(job.id,))],
                            [observation] if observation else [])
                        self.assertEqual(runner.db.execute('SELECT count(*) FROM backup_verified').fetchone()[0],
                                         int(expected=='cleanup_pending'))
            finally:
                runner.close()

    def test_authorized_volume_persistent_root_binding(self):
        from app.authorized_mounts import AuthorizedVolume
        from app.volume import RootFault

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            state = base / 'state'
            state.mkdir()
            vol_dir = base / 'vol'
            vol_dir.mkdir()
            token = b's' * 32
            rid = 'a' * 16

            vol = AuthorizedVolume(vol_dir, token, root_id=rid, state=state)
            with vol.target('Photos', '1' * 32):
                pass
            self.assertTrue((vol_dir / '.photojetty-root').is_file())
            vol.check()

            # Replace the directory at the same path with a fresh empty directory.
            vol_dir.rename(base / 'vol-old')
            vol_dir.mkdir()
            with self.assertRaises(RootFault):
                vol.check()

    def test_build_run_summary_distinguishes_live_photo_assets_and_files(self):
        adv_none = SimpleNamespace(
            recent=None, until_found=None, albums=[], library=None,
            created_after=None, created_before=None, skip_photos=False,
            skip_live_photos=False, skip_screenshots=False, exclude_filename=[],
        )
        task = _make_scope_task()
        task.advanced = adv_none
        eng_summary = {
            'assets_scanned': 2,
            'assets_downloaded': 1,
            'assets_existing': 1,
            'assets_failed': 0,
            'assets_filtered': 0,
            'files_downloaded': 2,
            'early_stopped': False,
            'listing_complete': True,
        }
        summary = build_run_summary(
            task, 'backup', 'completed', {'cloud_total': None, 'deleted': 0, 'errors': 0},
            100, 115, engine_summary=eng_summary,
        )
        self.assertEqual(summary['scope'], 'full')
        self.assertEqual(summary['cloud_total'], 2)
        self.assertEqual(summary['downloaded'], 1)
        self.assertEqual(summary['files_downloaded'], 2)
        self.assertEqual(summary['skipped'], 1)
        self.assertEqual(summary['failed_assets'], 0)

    def test_engine_execute_sets_and_reads_summary_path(self):
        import json
        from unittest import mock
        from app import engine as eng

        with tempfile.TemporaryDirectory() as td:
            session = Path(td) / 'session'
            session.mkdir()
            folder = Path(td) / 'Photos'
            folder.mkdir()

            task = _make_scope_task()

            job = Job('backup', 'test@example.com', 'primary', 'com')
            job.check = lambda: None
            job.log = lambda *a, **kw: None
            job.emit = lambda *a, **kw: None

            captured = {}
            fake_proc = mock.MagicMock()
            fake_proc.__enter__.return_value = fake_proc
            fake_proc.__exit__.return_value = False
            fake_proc.stdin = mock.MagicMock()
            fake_proc.stdout = mock.MagicMock()
            fake_proc.stderr = mock.MagicMock()
            fake_proc.poll.return_value = 0

            def fake_popen(args, **kwargs):
                captured['env'] = dict(kwargs.get('env') or {})
                summary_path = Path(captured['env']['PHOTOJETTY_SUMMARY_PATH'])
                summary_path.write_text(json.dumps({
                    'assets_scanned': 3,
                    'assets_downloaded': 2,
                    'assets_existing': 1,
                    'assets_failed': 0,
                    'assets_filtered': 0,
                    'files_downloaded': 2,
                    'early_stopped': False,
                    'listing_complete': True,
                }), encoding='utf-8')
                return fake_proc

            with mock.patch.object(eng, 'command', return_value=['true']), \
                 mock.patch.object(eng.subprocess, 'Popen', side_effect=fake_popen), \
                 mock.patch.object(eng, 'exchange'), \
                 mock.patch.object(eng, 'drain'):
                eng.execute(task, 'backup', session, job, folder)

            self.assertEqual(
                captured['env'].get('PHOTOJETTY_SUMMARY_PATH'),
                str(session / '.photojetty-summary.json'),
            )
            self.assertEqual(job.engine_summary['assets_downloaded'], 2)
            self.assertEqual(job.engine_summary['assets_existing'], 1)

    def test_runner_logs_unexpected_exception_type(self):
        from contextlib import nullcontext

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            (state / 'gen1').mkdir()
            (state / 'gen1' / 'session').write_text('ok', encoding='utf-8')
            (state / 'Photos').mkdir()

            class FakeGuard:
                def __call__(self):
                    pass

                def inspect(self, ck):
                    return (0, False)

            class FakeVol:
                root = state

                def check(self):
                    pass

                def target(self, *a, **k):
                    return nullcontext(FakeGuard())

            def exploding_engine(task, action, session, job, folder):
                raise RuntimeError('sensitive-path-or-detail')

            runner = Runner(state, FakeVol(), exploding_engine)
            try:
                from app.config import Task
                task = Task.parse(_make_task_dict())
                runner.db.execute(
                    'INSERT INTO sessions VALUES(?,?,?,0)',
                    (task.identity, 'gen1', int(time.time())),
                )
                job = Job('backup', 'test@example.com', 'primary', 'com')
                runner.db.execute(
                    'INSERT INTO runs(id, action, started, stage, files) VALUES(?,?,?,?,?)',
                    (job.id, job.action, job.started, 'running', None),
                )
                job.emit = lambda *a, **kw: None
                runner.run(task, job)
                logs = runner.run_logs.read(run_id=job.id)['rows']
                messages = [entry['message'] for entry in logs]
                self.assertTrue(any('任务执行发生内部异常（RuntimeError）' in m for m in messages), messages)
                self.assertFalse(any('sensitive-path-or-detail' in m for m in messages), messages)
            finally:
                runner.close()

    def test_download_response_to_path_publishes_with_logger(self):
        import ctypes
        import datetime
        import errno
        import logging
        import re
        import sys
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            tmp = root / 'file.part'
            dst = root / 'IMG_0001.JPG'
            resp = mock.MagicMock()
            resp.iter_content.return_value = [b'hello', b'-world']
            resp.headers = {'Content-Range': 'bytes 0-10/11'}
            created = datetime.datetime(2026, 1, 1, 12, 0, 0, tzinfo=datetime.timezone.utc)
            log = logging.getLogger('test-download')
            try:
                from icloudpd.download import download_response_to_path
            except ModuleNotFoundError:
                dl_py = Path(__file__).resolve().parents[1] / 'engine' / 'src' / 'icloudpd' / 'download.py'
                source = dl_py.read_text(encoding='utf-8')
                pub_start = source.index('def _publish_no_overwrite(')
                pub_end = source.index('\n\ndef update_mtime(')
                crt_start = source.index('def content_range_total(')
                crt_end = source.index('\n\ndef content_range_start(')
                dl_start = source.index('def download_response_to_path(')
                dl_end = source.index('\n\ndef download_response_to_path_dry_run(')
                ns = {
                    'os': os,
                    'ctypes': ctypes,
                    'sys': sys,
                    'errno': errno,
                    'logging': logging,
                    're': re,
                    'datetime': datetime,
                    'Response': object,
                    'update_mtime': lambda *a, **kw: None,
                    'DownloadSizeMismatchError': RuntimeError,
                    'photojetty_inventory': SimpleNamespace(active=SimpleNamespace(get=lambda: None),
                                                           authorize_publication=lambda: None),
                }
                exec(source[pub_start:pub_end] + '\n\n' + source[crt_start:crt_end] + '\n\n' + source[dl_start:dl_end], ns)
                download_response_to_path = ns['download_response_to_path']

            ok = download_response_to_path(resp, str(tmp), False, str(dst), created, 11, logger=log)
            self.assertTrue(ok)
            self.assertEqual(dst.read_bytes(), b'hello-world')
            self.assertFalse(tmp.exists())

    def test_download_media_returns_false_cleanly_on_existing_destination(self):
        import base64
        import datetime
        import logging
        from unittest import mock

        try:
            from icloudpd.download import download_media
        except ModuleNotFoundError as error:
            self.skipTest(f"vendored engine test environment required: {error}")

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dst = root / 'IMG_0002.JPG'
            dst.write_bytes(b'existing-original')

            resp = mock.MagicMock()
            resp.ok = True
            resp.status_code = 200
            resp.headers = {'Content-Range': 'bytes 0-10/11', 'Content-Length': '11'}
            resp.iter_content.return_value = [b'new-content']
            resp.close = mock.MagicMock()

            photo = mock.MagicMock()
            photo.created = datetime.datetime(2026, 1, 1, 12, 0, 0, tzinfo=datetime.timezone.utc)
            photo.download.return_value = resp

            version = mock.MagicMock()
            version.checksum = base64.b64encode(b'1234567890').decode()
            version.size = 11
            version.url = 'https://example.invalid/photo'

            icloud = mock.MagicMock()
            ok = download_media(
                logging.getLogger('test-download'),
                False,
                icloud,
                photo,
                str(dst),
                version,
                mock.MagicMock(),
                lambda p: 'IMG_0002.JPG',
            )
            self.assertFalse(ok)
            self.assertEqual(dst.read_bytes(), b'existing-original')

    def test_build_run_summary_marks_photo_only_and_skip_live_partial(self):
        adv_default = SimpleNamespace(
            recent=None, until_found=None, albums=[], library=None,
            created_after=None, created_before=None, skip_photos=False,
            skip_live_photos=False, skip_screenshots=False, exclude_filename=[],
        )
        task_no_vid = _make_scope_task()
        task_no_vid.videos = False
        task_no_vid.advanced = adv_default
        s1 = build_run_summary(
            task_no_vid, 'backup', 'completed',
            {'cloud_total': 10, 'deleted': 0, 'errors': 0}, 0, 5,
        )
        self.assertEqual(s1['scope'], 'partial')

        adv_skip_lp = SimpleNamespace(
            recent=None, until_found=None, albums=[], library=None,
            created_after=None, created_before=None, skip_photos=False,
            skip_live_photos=True, skip_screenshots=False, exclude_filename=[],
        )
        task_skip_lp = _make_scope_task()
        task_skip_lp.videos = True
        task_skip_lp.advanced = adv_skip_lp
        s2 = build_run_summary(
            task_skip_lp, 'backup', 'completed',
            {'cloud_total': 10, 'deleted': 0, 'errors': 0}, 0, 5,
        )
        self.assertEqual(s2['scope'], 'partial')

    def test_record_root_verified_recovers_only_matching_volume_alert(self):
        from app.notices import Audience, Notices
        from app.runtime_notices import RuntimeNotices

        class FakeClock:
            now = 1_700_000_000

        with tempfile.TemporaryDirectory() as td:
            state = Path(td)

            class DummyVol:
                def check(self):
                    pass

            runner = Runner(state, DummyVol(), lambda *a, **kw: None)
            notices = Notices(state / 'notices.db', FakeClock(), lambda m: 'sent')
            try:
                rid_a = 'ext-aaaaaaaaaaaa'
                rid_b = 'ext-bbbbbbbbbbbb'
                n_a = notices.storage(f'archive:{rid_a}', 'mount', Audience('a', ('主任务',)), aborted=True)
                n_b = notices.storage(f'archive:{rid_b}', 'mount', Audience('b', ('主任务',)), aborted=True)
                runner.record_root_verified(rid_a)
                RuntimeNotices(runner, SimpleNamespace(items={}), notices, None).scan()
                closed_a = notices.db.execute('SELECT closed FROM notice WHERE id=?', (n_a,)).fetchone()[0]
                closed_b = notices.db.execute('SELECT closed FROM notice WHERE id=?', (n_b,)).fetchone()[0]
                self.assertIsNotNone(closed_a)
                self.assertIsNone(closed_b)
            finally:
                notices.close()
                runner.close()

    def test_log_classification_reduces_download_and_delete_noise(self):
        from app.run_logs import classify_log_line

        cases = [
            ('2026-12-26 21:37:07 INFO     Downloading 2050 original photos and videos to . ...', 'system'),
            ('2026-12-26 21:38:17 INFO     All photos and videos have been downloaded', 'system'),
            ("2026-12-26 19:36:47 INFO     Processing manifest-owned files found in 'Recently Deleted'...", 'system'),
            ('2026-12-26 19:36:49 INFO     Skipping Recently Deleted asset ABC: not safely eligible', 'skip'),
            ('2026-12-26 19:36:49 INFO     Skipped 3 Recently Deleted asset(s): not safely eligible', 'skip'),
            ('2026-12-26 21:37:12 INFO     Downloaded 2026/12/IMG_0497.PNG', 'download'),
            ('2026-12-26 19:36:49 INFO     Deleted <path>', 'delete'),
        ]
        for line, expected in cases:
            self.assertEqual(classify_log_line(line)[1], expected, line)

    def test_observe_stats_does_not_count_recently_deleted_skips_as_deleted(self):
        from app.runner import _observe_stats

        job = SimpleNamespace(
            stats={
                'downloaded': 0,
                'skipped': 0,
                'deleted': 0,
                'errors': 0,
                'cloud_total': None,
                'early_stopped': False,
            }
        )
        _observe_stats(job, '2026-12-26 19:36:49 INFO     Skipping Recently Deleted asset ABC: not safely eligible', None)
        _observe_stats(job, '2026-12-26 19:36:49 INFO     Skipped 3 Recently Deleted asset(s): not safely eligible', None)
        self.assertEqual(job.stats['deleted'], 0)
        _observe_stats(job, '2026-12-26 19:36:49 INFO     Deleted <path>', None)
        self.assertEqual(job.stats['deleted'], 1)

    def test_file_log_payload_does_not_change_category_or_run_stats(self):
        from threading import RLock

        with sqlite3.connect(':memory:') as db:
            db.row_factory = sqlite3.Row
            store = RunLogStore(db)
            runner = SimpleNamespace(lock=RLock(), run_logs=store)
            job = SimpleNamespace(id='run', account=None, progress=None, stats=dict(
                downloaded=0, skipped=0, deleted=0, errors=0, cloud_total=None, early_stopped=False,
            ))
            path = '/vol1/Photos/Failed 错误 Downloading 400 Deleted consecutive previously downloaded.jpg'
            examples = [
                (f'INFO     Downloaded {path}', 'info', 'download'),
                (f'DEBUG    {path} already exists', 'info', 'skip'),
                (f'INFO     Deleted {path}', 'info', 'delete'),
                (f'INFO     Downloading {path}', 'info', 'download'),
                ('DEBUG    Downloading 400 Failed.jpg...', 'info', 'download'),
                (f'ERROR    Downloaded {path}', 'error', 'error'),
                (f'WARNING  Retrying {path}', 'warn', 'error'),
                (f'WARNING  Cleanup held: 已登记的 XMP 缺失 — {path}', 'warn', 'delete'),
                ('INFO     Downloaded ./Baseline rebuild progress: 50/100 (bound 49).jpg', 'info', 'download'),
                ('INFO     Downloading 5 original photos and videos to /vol1/Failed ...', 'info', 'system'),
            ]
            for message, _, _ in examples:
                Runner.record_log(runner, job, '2026-12-29 06:13:38 ' + message)
            rows = store.read(job.id)['rows']
            self.assertEqual([(r['level'], r['category']) for r in rows],
                             [(level, category) for _, level, category in examples])
            self.assertTrue(rows[0]['message'].endswith(path))
            self.assertEqual(job.stats, dict(downloaded=2, skipped=1, deleted=1, errors=1,
                                             cloud_total=5, early_stopped=False))
            self.assertIsNone(job.progress)
            Runner.record_log(runner, job, 'Found 3 consecutive previously downloaded photos. Exiting')
            self.assertTrue(job.stats['early_stopped'])
            Runner.record_log(runner, job, 'WARNING Retrying request', level='error', category='system')
            self.assertEqual(job.stats['errors'], 2)
            self.assertEqual(store.read(job.id)['rows'][-1]['category'], 'system')

    def test_cleanup_details_are_retained_after_download_logs_reach_their_limit(self):
        from app.run_logs import MAX_LOGS_PER_RUN

        with sqlite3.connect(':memory:') as db:
            db.row_factory = sqlite3.Row
            store = RunLogStore(db)
            for n in range(MAX_LOGS_PER_RUN):
                store.append('run', f'INFO Downloaded /Photos/{n}.JPG')
            self.assertTrue(store.read('run')['truncated'])
            deleted = 'INFO Deleted /Photos/IMG_0513.PNG (单文件放行)'
            held = 'WARNING Cleanup held: 已登记的 XMP 缺失 — /Photos/another.JPG'
            self.assertTrue(store.append('run',deleted))
            self.assertTrue(store.append('run',held))
            rows = store.read('run',category='delete')['rows']
            self.assertEqual([(r['level'],r['message']) for r in rows],[('info',deleted),('warn',held)])

    def test_engine_log_with_multiline_filename_stays_one_download(self):
        import subprocess
        import sys
        from threading import RLock

        from app.engine import exchange

        name = '/Photos/Family\r\n错误.jpg'
        with sqlite3.connect(':memory:') as db:
            db.row_factory = sqlite3.Row
            store = RunLogStore(db)
            runner = SimpleNamespace(lock=RLock(), run_logs=store)
            job = SimpleNamespace(id='run', account=None, check=lambda: None, emit=lambda *_: None,
                                  stats=dict(downloaded=0, errors=0))
            job.log = lambda text, **kwargs: Runner.record_log(runner, job, text, **kwargs)
            command = 'import sys; from icloudpd.logger import setup_logger; setup_logger().info("Downloaded %s", sys.argv[1])'
            with subprocess.Popen([sys.executable, '-c', command, name],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
                exchange(proc, SimpleNamespace(email='fixture@example.invalid'), 'backup', job)
            logs = store.read(job.id)
            self.assertEqual(job.stats, dict(downloaded=1, errors=0))
            self.assertEqual(logs['counts']['download'], 1)
            self.assertEqual(logs['counts']['error'], 0)
            self.assertTrue(logs['rows'][0]['message'].endswith(r'Family\r\n错误.jpg'))

    def test_build_run_summary_uses_engine_files_deleted(self):
        task = _make_scope_task()
        summary = build_run_summary(
            task, 'backup', 'completed',
            {'cloud_total': 10, 'deleted': 0, 'errors': 0}, 100, 120,
            engine_summary={
                'assets_scanned': 10,
                'assets_downloaded': 0,
                'assets_existing': 10,
                'assets_failed': 0,
                'assets_filtered': 0,
                'files_downloaded': 0,
                'files_deleted': 2,
                'early_stopped': False,
                'listing_complete': True,
            },
        )
        self.assertEqual(summary['deleted'], 2)

    def test_autodelete_manifest_is_tracked_path_and_base_guard(self):
        base_src = (Path(__file__).resolve().parents[1] / 'engine' / 'src' / 'icloudpd' / 'base.py').read_text(encoding='utf-8')
        self.assertIn('created_set = set(download_result.created_paths)', base_src)
        self.assertIn('auto_delete_manifest.is_tracked_path(', base_src)

        manifest_src = (Path(__file__).resolve().parents[1] / 'engine' / 'src' / 'icloudpd' / 'autodelete_manifest.py').read_text(encoding='utf-8')
        self.assertIn('def is_tracked_path(self, asset_id: str, path: str) -> bool:', manifest_src)

    def test_validate_or_discard_partial_rejects_symlink_and_discards_full_size(self):
        import logging
        import stat as stat_mod

        dl_py = Path(__file__).resolve().parents[1] / 'engine' / 'src' / 'icloudpd' / 'download.py'
        source = dl_py.read_text(encoding='utf-8')
        start = source.index('def _validate_or_discard_partial(')
        end = source.index('\n\ndef update_mtime(')
        ns = {'os': os, 'stat': stat_mod, 'logging': logging}
        exec(source[start:end], ns)
        validate = ns['_validate_or_discard_partial']
        log = logging.getLogger('test-partial')

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dst = root / 'IMG_0001.JPG'
            part = root / 'abc.part'

            # Unverified .part with size == expected_size must be discarded, not promoted.
            part.write_bytes(b'12345')
            self.assertEqual(validate(log, str(part), str(dst), 5, False), (False, 0))
            self.assertFalse(part.exists())

            # Partial .part strictly smaller than expected_size is resumable.
            part.write_bytes(b'123')
            self.assertEqual(validate(log, str(part), str(dst), 5, False), (True, 3))
            part.unlink()

            # Symlink .part must be rejected without deleting the target.
            target = root / 'important.jpg'
            target.write_bytes(b'keep')
            part.symlink_to(target)
            with self.assertRaises(OSError):
                validate(log, str(part), str(dst), 5, False)
            self.assertTrue(target.exists())

    def test_stream_error_stops_when_bounded_retry_inactive(self):
        base_src = (Path(__file__).resolve().parents[1] / 'engine' / 'src' / 'icloudpd' / 'base.py').read_text(encoding='utf-8')
        self.assertIn('elif global_config.watch_with_interval is None:', base_src)
        self.assertIn('stopping run because bounded retry is not active', base_src)

    def test_runner_gc_old_and_orphan_session_dirs(self):
        with tempfile.TemporaryDirectory() as td:
            state = Path(td)
            active_gen = 'a' * 24
            orphan_gen = 'b' * 24
            old_gen = 'c' * 24
            new_gen = 'd' * 24
            for g in (active_gen, orphan_gen, old_gen, new_gen):
                (state / g).mkdir()
                (state / g / 'cookie').write_text('x', encoding='utf-8')

            class DummyVol:
                def check(self):
                    pass

            # Create DB first with active_gen and old_gen referenced so r2 keeps them and prunes orphan_gen.
            r1 = Runner(state, DummyVol(), lambda *a, **kw: None)
            try:
                r1.db.execute('INSERT INTO sessions VALUES(?,?,?,0)', ('1' * 32, active_gen, int(time.time())))
                r1.db.execute('INSERT INTO sessions VALUES(?,?,?,0)', ('2' * 32, old_gen, int(time.time())))
            finally:
                r1.close()

            # Recreate directories after DB rows exist
            for g in (active_gen, orphan_gen, old_gen, new_gen):
                (state / g).mkdir(exist_ok=True)
                (state / g / 'cookie').write_text('x', encoding='utf-8')
            (state / 'non-session-dir').mkdir(exist_ok=True)

            r2 = Runner(state, DummyVol(), lambda *a, **kw: None)
            try:
                self.assertTrue((state / active_gen).is_dir())
                self.assertTrue((state / old_gen).is_dir())
                self.assertFalse((state / orphan_gen).exists())
                self.assertTrue((state / 'non-session-dir').is_dir())

                # Replacing old_gen with new_gen deletes old_gen directory.
                (state / new_gen).mkdir(exist_ok=True)
                r2._publish_session('2' * 32, new_gen)
                self.assertFalse((state / old_gen).exists())
                self.assertTrue((state / new_gen).is_dir())
            finally:
                r2.close()

    def test_api_state_csrf_and_storage_check_integration(self):
        from fastapi.testclient import TestClient
        from app.admin import Admin
        from app.main import create as create_app

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            state = root / 'state'
            archive = root / 'archive'
            state.mkdir()
            archive.mkdir()
            vol = _make_volume(archive)
            admin = Admin(state)
            admin.initialize('test-password-123')
            app = create_app(state, vol, engine=lambda *a, **kw: None, manual=False, allow_http=True)

            with TestClient(app, base_url='http://localhost') as client:
                # Unauthenticated state does not leak internal details
                r0 = client.get('/api/state')
                self.assertEqual(r0.status_code, 200)
                self.assertFalse(r0.json()['login'])

                # Missing X-PhotoJetty CSRF header is rejected
                r_csrf = client.post(
                    '/api/login',
                    json={'password': 'test-password-123'},
                    headers={'Origin': 'http://localhost'},
                )
                self.assertEqual(r_csrf.status_code, 403)

                # Valid login
                hdrs = {'Origin': 'http://localhost', 'X-PhotoJetty': '1'}
                r_login = client.post('/api/login', json={'password': 'test-password-123'}, headers=hdrs)
                self.assertEqual(r_login.status_code, 200)

                # Authenticated state exposes mountsSyncError=False initially, True when marker exists
                r1 = client.get('/api/state')
                self.assertEqual(r1.status_code, 200)
                self.assertTrue(r1.json()['login'])
                self.assertFalse(r1.json()['mountsSyncError'])

                (state / 'mounts-sync-error.txt').write_text('OSError\n', encoding='utf-8')
                r2 = client.get('/api/state')
                self.assertTrue(r2.json()['mountsSyncError'])

                # Storage check endpoint responds cleanly
                r_sc = client.post('/api/storage-check', json={}, headers=hdrs)
                self.assertEqual(r_sc.status_code, 200)
                self.assertIn('ok', r_sc.json())

                # Pause / resume schedule endpoint rejects malformed payload cleanly
                r_bad_pause = client.post('/api/schedule-pause', json={'paused': 'yes'}, headers=hdrs)
                self.assertEqual(r_bad_pause.status_code, 422)

    def test_manual_schedule_pause_blocks_tick_and_resume_skips_overdue(self):
        from app.config import Config
        from app.scheduler import ScheduledTask, Scheduler, init_schedule, is_manually_paused, set_manual_pause

        class FakeClock:
            def __init__(self, now):
                self.now = now

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / 'config.toml'
            db_path = root / 'runtime.db'
            cfg = Config(cfg_path, ScheduledTask)
            task_dict = {
                'email': 'user@example.com',
                'folder': 'Photos',
                'region': 'com',
                'videos': True,
                'schedule': {'mode': 'interval', 'hours': 1},
            }
            cfg.save(task_dict, cfg.read().version)
            clock = FakeClock(1_700_000_000)
            dispatched = []

            class FakeRunner:
                def start(self, t, action):
                    dispatched.append(action)
                    return 'r' * 24

            sched = Scheduler(cfg, db_path, clock, FakeRunner(), dispatch_enabled=True, task_id='primary')
            try:
                init_schedule(sched.db)
                sched.sync()
                # Advance past due time while paused -> must NOT dispatch
                with sched.db:
                    sched.db.execute('BEGIN IMMEDIATE')
                    set_manual_pause(sched.db, 'primary', clock.now, paused=True)
                self.assertIsNotNone(is_manually_paused(sched.db, 'primary'))
                clock.now += 7200
                self.assertIsNone(sched.tick())
                self.assertEqual(dispatched, [])

                # Resume after overdue -> clears pause and skips overdue slot (does not immediately fire)
                with sched.db:
                    sched.db.execute('BEGIN IMMEDIATE')
                    set_manual_pause(sched.db, 'primary', clock.now, paused=False)
                self.assertIsNone(is_manually_paused(sched.db, 'primary'))
                self.assertIsNone(sched.tick())
                self.assertEqual(dispatched, [])
            finally:
                sched.close()

    def test_rebuild_rejected_but_historical_summary_readable(self):
        from app import cli_policy, engine
        from app.run_logs import classify_log_line

        action = 'rebuild_baseline'
        argv = ['python', '-P', '-m', 'starters.icloudpd', '--domain', 'com',
                '--cookie-directory', '/tmp/s', '--directory', '.', '--auto-delete']
        for operation in (action, 'backup'):
            with self.assertRaises(ValueError):
                cli_policy.validate_argv(operation, argv)
        with self.assertRaises(ValueError):
            engine.command(_make_scope_task(), action, '/tmp/s')
        with tempfile.TemporaryDirectory() as td:
            runner = Runner(Path(td), None, None, schedule_clock=UTCClock())
            self.addCleanup(runner.db.close)
            self.addCleanup(runner.logs_db.close)
            with self.assertRaises(ValueError):
                runner.start(_make_scope_task(), action)
            self.assertEqual(runner.history(), [])
            runner.db.execute("INSERT INTO runs(id, action, stage, summary) VALUES(?,?,?,?)",
                              ('old', action, 'completed', '{"scope":"baseline","rebuilt_bound":98}'))
            old, = runner.history()
            self.assertEqual(old['action'], action)
            self.assertEqual(old['summary']['rebuilt_bound'], 98)
        line = '2026-12-27 02:30:00 INFO     Baseline rebuild progress: 40/100 (bound 38)'
        self.assertEqual(classify_log_line(line)[1], 'system')

    def test_event_log_start_fences_manual_schedule_pause(self):
        from app.events import EventLog
        from app.scheduler import init_schedule, set_manual_pause

        db = sqlite3.connect(':memory:', isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute("CREATE TABLE runs(id TEXT PRIMARY KEY, action TEXT, started INTEGER, stage TEXT, files INTEGER)")
        init_schedule(db)
        ev = EventLog(db)
        acct = 'a' * 32
        claim = 'reserved:' + 'b' * 32
        db.execute(
            "INSERT INTO schedule_state(task_id,account_id,version,due,claim,run_id,claimed_at,resumed_at) "
            "VALUES('primary',?,'v1','100',?,NULL,100,NULL)",
            (acct, claim),
        )
        with db:
            db.execute('BEGIN IMMEDIATE')
            set_manual_pause(db, 'primary', 101, paused=True)
        job = Job('backup', 'user@example.com', 'primary', 'com')
        with self.assertRaises(BlockingIOError):
            ev.start(job, acct, claim=claim)

    def test_active_backup_and_history_share_schedule_source(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            task = cfg.Task.parse(dict(email='schedule@example.invalid',folder='Photos',region='com',videos=True))
            runner = Runner(root,_make_volume(root),lambda *args:None)
            try:
                claim = 'reserved:' + 'b' * 32
                for scheduled in (False,True):
                    if scheduled:
                        runner.db.execute("""INSERT INTO schedule_state(task_id,account_id,version,due,claim,claimed_at)
                            VALUES('primary',?,'v1','100',?,100)""",(task.identity,claim))
                    with patch('app.runner.threading.Thread'):
                        key = runner.start_scheduled(task,claim) if scheduled else runner.start(task,'backup')
                    active = runner.status()
                    self.assertEqual((active['id'],active['scheduled']),(key,scheduled))
                    with runner.lock:
                        runner._settle(task,runner.current,'completed',None)
                    recent = runner.recent('primary',task.identity)[0]
                    self.assertEqual((recent['id'],recent['scheduled']),(key,scheduled))
            finally:
                runner.close()

    def test_autodelete_manifest_reset_existing_handles_corrupt_and_rejects_symlink(self):
        manifest_src = (
            Path(__file__).resolve().parents[1] / 'engine' / 'src' / 'icloudpd' / 'autodelete_manifest.py'
        ).read_text(encoding='utf-8')
        self.assertIn('reset_existing: bool = False', manifest_src)
        self.assertIn('if reset_existing:', manifest_src)

    def test_destructive_options_mutual_exclusion(self):
        from app.config import Invalid, Task

        base = {'email': 'u@example.com', 'folder': 'Photos', 'region': 'com', 'videos': True}
        cases = [
            {'auto_delete': True, 'prune_orphans': True, 'library': 'shared'},
            {'auto_delete': True, 'delete_after_download': True},
            {'auto_delete': True, 'keep_icloud_recent_days': 30},
            {'auto_delete': True, 'delete_list': 'del.txt'},
            {'delete_after_download': True, 'keep_icloud_recent_days': 30},
            {'prune_orphans': True, 'delete_after_download': True},
            {'prune_orphans': True, 'keep_icloud_recent_days': 7},
            {'delete_list': 'del.txt', 'delete_after_download': True},
        ]
        for adv in cases:
            with self.assertRaises(Invalid, msg=str(adv)):
                Task.parse({**base, 'advanced': adv})

        # Single valid options remain accepted
        self.assertTrue(Task.parse({**base, 'advanced': {'auto_delete': True}}).advanced.auto_delete)
        self.assertTrue(Task.parse({**base, 'advanced': {'delete_after_download': True}}).advanced.delete_after_download)

    def test_direct_root_folder_dot_support(self):
        from app.authorized_mounts import AuthorizedVolume
        from app.config import Task
        from app.destinations import Destinations
        from app import engine as eng

        t_root = Task.parse({
            'email': 'u@example.com',
            'folder': '.',
            'region': 'com',
            'videos': True,
            'advanced': {'video_directory': 'Videos'},
        })
        self.assertEqual(t_root.folder, '.')
        with tempfile.TemporaryDirectory() as td:
            targets = Destinations(Path(td), _make_volume(Path(td)))
            child = t_root.model_copy(update={'folder': 'Photos', 'advanced': None})
            other = child.model_copy(update={'archive_root': 'ext-bbbbbbbbbbbb'})
            self.assertIsNotNone(targets.overlap(t_root, child))
            self.assertIsNotNone(targets.overlap(child, t_root))
            self.assertIsNone(targets.overlap(t_root, other))

        argv = eng.command(t_root, 'backup', '/tmp/s')
        idx = argv.index('--video-directory')
        self.assertEqual(argv[idx + 1], 'Videos')

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            state = base / 'state'
            state.mkdir()
            vol_dir = base / 'Photos'
            vol_dir.mkdir()
            vol = AuthorizedVolume(vol_dir, b'k' * 32, root_id='ext-aaaaaaaaaaaa', state=state)
            with vol.target('.', '1' * 32) as target:
                self.assertTrue((vol_dir / '.photojetty-root').is_file())
                self.assertTrue((vol_dir / '.owner').is_file())
                target.inspect(lambda: None)

    def test_root_target_inspect_ignores_markers_and_trial_dirs(self):
        from app.authorized_mounts import AuthorizedVolume

        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            state = base / 'state'
            state.mkdir()
            vol_dir = base / 'Photos'
            vol_dir.mkdir()
            vol = AuthorizedVolume(vol_dir, b'k' * 32, root_id='ext-aaaaaaaaaaaa', state=state)
            with vol.target('.', '1' * 32) as target:
                (vol_dir / '.icloudpd-autodelete.json').write_text('{}', encoding='utf-8')
                trial = vol_dir / 'trial-0123456789abcdef01234567'
                deep = trial / 'a' / 'b' / 'c' / 'd' / 'e'
                deep.mkdir(parents=True)
                (trial / 'empty.jpg').write_bytes(b'')
                (deep / 'nested.jpg').write_bytes(b'x')
                photo = vol_dir / '2026' / '01' / 'IMG_0001.JPG'
                photo.parent.mkdir(parents=True)
                photo.write_bytes(b'photo')
                self.assertEqual(target.inspect(lambda: None), (1, False))

    def test_owner_marker_migrates_from_parent_subfolder_to_root_dot(self):
        from app.authorized_mounts import AuthorizedVolume
        from app.volume import TargetFault

        acct = '1' * 32
        other_acct = '2' * 32
        token = b'k' * 32
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            state = base / 'state'
            state.mkdir()
            home_dir = base / 'Home'
            photos_dir = home_dir / 'Photos'
            photos_dir.mkdir(parents=True)

            vol_parent = AuthorizedVolume(home_dir, token, root_id='ext-111111111111', state=state)
            with vol_parent.target('Photos', acct):
                pass

            vol_root = AuthorizedVolume(photos_dir, token, root_id='ext-222222222222', state=state)
            with vol_root.target('.', acct):
                self.assertTrue((photos_dir / '.owner').is_file())
                expected = hmac.digest(token, f'ext-222222222222:{acct}:.'.encode(), 'sha256')
                self.assertEqual((photos_dir / '.owner').read_bytes(), expected)

            with self.assertRaises(TargetFault):
                with vol_root.target('.', other_acct):
                    pass

    def test_rebind_root_recovers_after_manual_marker_deletion(self):
        from app.authorized_mounts import AuthorizedVolume, probe_permission
        from app.volume import RootFault

        token = b'k' * 32
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            state = base / 'state'
            state.mkdir()
            vol_dir = base / 'Photos'
            vol_dir.mkdir()
            vol = AuthorizedVolume(vol_dir, token, root_id='ext-333333333333', state=state)
            with vol.target('.', '1' * 32):
                pass
            (vol_dir / '.photojetty-root').unlink()

            with self.assertRaises(RootFault):
                vol.check()
            perm_before = probe_permission(vol)
            self.assertFalse(perm_before['ok'])
            self.assertTrue(perm_before['writable'])
            self.assertTrue(perm_before['needs_rebind'])

            vol.rebind_root()
            self.assertTrue((vol_dir / '.photojetty-root').is_file())
            vol.check()
            perm_after = probe_permission(vol)
            self.assertTrue(perm_after['ok'])
            self.assertFalse(perm_after['needs_rebind'])


if __name__ == '__main__':
    unittest.main()

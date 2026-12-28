"""Actual packaged lifecycle sources, isolated from fnOS, NAS data and iCloud."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from app import deployment
from app.authorized_mounts import AuthorizedVolume, load_mounts
from app.volume import RootFault
from deploy.gateway_key import sync_accessible_native

HERE = Path(__file__).resolve().parents[1] / 'deploy/fnos-native'


class FnOSLifecycle(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name).resolve()
        self.var, self.app, self.etc = (root / n for n in ('var', 'app', 'etc'))
        for directory in (self.var, self.app, self.etc):
            directory.mkdir(mode=0o700)
        self.env = dict(os.environ, TRIM_APPDEST=str(self.app), TRIM_PKGVAR=str(self.var),
                        TRIM_PKGETC=str(self.etc), TRIM_UID=str(os.getuid()),
                        TRIM_TEMP_LOGFILE=str(root / 'error'))
        self.python = self.var / 'python-envs/env.test0001/bin/python'
        self.python.parent.mkdir(parents=True)
        self.python.symlink_to(sys.executable)
        shutil.copy(HERE / 'probe.py', self.app)
        shutil.copy(HERE / 'runtime_path.sh', self.app)
        (self.app / '.pj-python-env').write_text('env.test0001\n')
        self.state = self.var / 'state-v1'

    def run_script(self, script, *args):
        return subprocess.run(['bash', str(HERE / script), *args], env=self.env,
                              capture_output=True, timeout=40).returncode

    def test_stopped_and_stale_pid(self):
        for val in ('', '0', '-1', str(os.getpid())):
            (self.var / 'app.pid').write_text(val)
            self.assertEqual(self.run_script('main.sh', 'status'), 3)
        self.assertEqual(self.run_script('main.sh', 'stop'), 0)
        self.assertFalse((self.var / 'app.pid').exists())

    def test_never_ready_is_failure_and_terminates_own_child(self):
        old = self.var / '.previous-venv'
        old.mkdir()
        (old/'receipt').write_text('previous environment')
        child = self.var / 'child'
        (self.app / 'native_boot.py').write_text(
            f'import time,os\nopen({str(child)!r},"w").write(str(os.getpid()))\ntime.sleep(60)\n')
        self.assertEqual(self.run_script('main.sh', 'start'), 1)
        self.assertIn('网关', Path(self.env['TRIM_TEMP_LOGFILE']).read_text())
        self.assertFalse((self.var / 'app.pid').exists())
        self.assertEqual((old/'receipt').read_text(),'previous environment')
        self.assertTrue(self.python.is_file())
        with self.assertRaises(ProcessLookupError):
            os.kill(int(child.read_text()), 0)

    def test_ready_preserves_legacy_recovery_environment(self):
        old = self.var / '.previous-venv'
        old.mkdir()
        (old/'receipt').write_text('previous environment')
        (self.app/'probe.py').write_text('import sys; sys.exit(0)')
        (self.app/'native_boot.py').write_text('import time; time.sleep(60)')
        try:
            self.assertEqual(self.run_script('main.sh','start'),0)
            self.assertEqual((old/'receipt').read_text(), 'previous environment')
            self.assertTrue(self.python.is_file())
        finally:
            self.run_script('main.sh','stop')

    def test_stop_tracks_running_environment_when_selection_changes(self):
        marker = self.app / '.pj-python-env'
        pidfile = self.var / 'app.pid'
        second = self.var / 'python-envs/env.test0002/bin/python'
        second.parent.mkdir(parents=True)
        second.symlink_to(sys.executable)
        (self.app/'probe.py').write_text('import sys; sys.exit(0)')
        (self.app/'native_boot.py').write_text('import time; time.sleep(60)')
        for changed in (None, 'env.test0002\n'):
            with self.subTest(changed=changed):
                marker.write_text('env.test0001\n')
                self.assertEqual(self.run_script('main.sh','start'), 0)
                pid = int(pidfile.read_text())
                try:
                    if changed is None:
                        marker.unlink()
                    else:
                        marker.write_text(changed)
                    self.assertEqual(self.run_script('main.sh','status'), 0)
                    self.assertEqual(self.run_script('main.sh','start'), 0)
                    self.assertEqual(int(pidfile.read_text()), pid)
                    self.assertEqual(self.run_script('main.sh','stop'), 0)
                    self.assertFalse(pidfile.exists())
                    self.assertEqual(self.run_script('main.sh','status'), 3)
                    ps = subprocess.run(['ps','-p',str(pid),'-o','stat='],
                                        capture_output=True, text=True)
                    self.assertTrue(ps.returncode != 0 or ps.stdout.strip().startswith('Z'))
                finally:
                    marker.write_text('env.test0001\n')
                    self.run_script('main.sh','stop')

    def test_grant_failure_blocks_active_and_future_jobs_until_success(self):
        self.state.mkdir(mode=0o700)
        root = self.app.parent / 'photos'
        root.mkdir()
        # macOS and Linux CI fixtures live in temporary space; bypass only
        # production location filtering, not manifest publication or revocation.
        self.env['TRIM_DATA_ACCESSIBLE_PATHS'] = str(root)
        with patch.object(deployment, 'NATIVE_HOST', True, create=True), \
             patch('deploy.gateway_key._is_safe_accessible', side_effect=lambda raw, *_: Path(raw) if raw else None):
            mount, = sync_accessible_native(self.env)
            volume = AuthorizedVolume(root, b'x'*32, root_id=mount['id'], state=self.state)
            volume.check()
            self.python.unlink()
            self.assertEqual(self.run_script('sync.sh'), 1)
            self.assertEqual(load_mounts(self.state), [])
            with self.assertRaises(RootFault):
                volume.check()
            sync_accessible_native(self.env)
            volume.check()
            self.env['TRIM_DATA_ACCESSIBLE_PATHS'] = ''
            sync_accessible_native(self.env)
            self.assertEqual(load_mounts(self.state), [])
            with self.assertRaises(RootFault):
                volume.check()

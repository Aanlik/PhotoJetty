"""Offline maintenance checks on isolated PhotoJetty directories."""
from pathlib import Path
from subprocess import CompletedProcess
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import importlib.util
import subprocess
from types import SimpleNamespace


path = Path(__file__).resolve().parents[1] / 'deploy/fnos-native/prune_envs.py'
spec = importlib.util.spec_from_file_location('prune_envs', path)
prune_envs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(prune_envs)


class PruneEnvironments(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.account = 'photojetty'
        self.uid = 501
        account = patch.object(prune_envs.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=self.uid))
        account.start()
        self.addCleanup(account.stop)
        stat = Path.stat
        def owned(path, *args, **kwargs):
            result = stat(path, *args, **kwargs)
            if path.name in {'env.current1', 'env.unused01', '.pj-python-env'}:
                return SimpleNamespace(st_uid=self.uid, st_mode=result.st_mode)
            return result
        ownership = patch.object(Path, 'stat', owned)
        ownership.start()
        self.addCleanup(ownership.stop)
        self.state = root/'state'
        self.slots = self.state/'python-envs'
        self.app = root/'app'
        self.rollback = root/'rollback'
        self.current = self.slots/'env.current1'
        self.previous = self.slots/'env.previous'
        self.unused = self.slots/'env.unused01'
        self.legacy = self.state/'venv'
        for path in (self.current, self.previous, self.unused, self.legacy, self.app, self.rollback):
            path.mkdir(parents=True)
        (self.app/'.pj-python-env').write_text(self.current.name+'\n')
        (self.rollback/'.pj-python-env').write_text(self.previous.name+'\n')
        (self.slots/'env.symlink1').symlink_to(self.legacy, target_is_directory=True)

    def process_check(self, code):
        run = subprocess.run
        def check(args, **kwargs):
            if args[0] == 'pgrep':
                self.assertEqual(args, ['pgrep', '-u', str(self.uid)])
                return CompletedProcess(args, code)
            return run(args, **kwargs)
        return patch.object(prune_envs.subprocess, 'run', side_effect=check)

    def test_wrong_account_blocks_removal_even_if_it_has_no_processes(self):
        with patch.object(prune_envs.pwd, 'getpwnam', return_value=SimpleNamespace(pw_uid=502)):
            with self.process_check(1), self.assertRaisesRegex(ValueError, '归属'):
                prune_envs.prune(self.state, self.app, [self.rollback], self.unused.name, self.account)
        self.assertTrue(self.unused.is_dir())

    def test_malformed_selection_blocks_resolution_and_cleanup(self):
        marker = self.app/'.pj-python-env'
        for content in (b'env.current1', b' env.current1\n', b'env.current1\n\n',
                        b'env.curren\x001\n'):
            with self.subTest(content=content):
                marker.write_bytes(content)
                with self.assertRaises(ValueError):
                    prune_envs.candidates(self.state, self.app, [self.rollback])
                with self.assertRaises(ValueError):
                    prune_envs.prune(self.state, self.app, [self.rollback], self.unused.name, self.account)
        self.assertTrue(self.unused.is_dir())

    def test_only_unreferenced_slot_is_removed(self):
        self.assertEqual(prune_envs.candidates(self.state, self.app, [self.rollback]), [self.unused])
        with self.process_check(1):
            for protected in (self.current.name, self.previous.name, 'env.symlink1', '../venv'):
                with self.assertRaises(ValueError):
                    prune_envs.prune(self.state, self.app, [self.rollback], protected, self.account)
            prune_envs.prune(self.state, self.app, [self.rollback], self.unused.name, self.account)
        self.assertFalse(self.unused.exists())
        self.assertTrue(all(p.is_dir() for p in (self.current, self.previous, self.legacy)))

    def test_running_package_or_failed_process_check_blocks_removal(self):
        for code in (0, 2):
            with self.process_check(code):
                with self.assertRaises(ValueError):
                    prune_envs.prune(self.state, self.app, [self.rollback], self.unused.name, self.account)
            self.assertTrue(self.unused.is_dir())

    def test_unreadable_reference_blocks_removal(self):
        (self.rollback/'.pj-python-env').unlink()
        with self.assertRaises(ValueError):
            prune_envs.prune(self.state, self.app, [self.rollback], self.unused.name, self.account)
        self.assertTrue(self.unused.is_dir())

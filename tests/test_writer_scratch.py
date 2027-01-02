"""A crashed child can only leave its own identifiable private staging object."""
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from app.scratch import init, recover
from icloudpd.photojetty_stage import StageState, current, staging


class WriterScratch(unittest.TestCase):
    def test_crash_recover_and_refuse_replacement(self):
        with TemporaryDirectory() as tmp, sqlite3.connect(Path(tmp)/'ledger') as db:
            root = Path(tmp).resolve()
            archive = root/'archive'
            archive.mkdir()
            init(db)
            env = dict(os.environ, PHOTOJETTY_STAGE_DB=str(root/'ledger'),
                       PYTHONPATH=str(Path(__file__).resolve().parents[1]/'engine/src'))
            for replace in (False, True):
                proc = subprocess.run([sys.executable, '-c',
                    "from icloudpd.photojetty_stage import staging; import sys,os; from pathlib import Path\n"
                    "with staging(sys.argv[1],'.photojetty-','media.partial') as d:\n"
                    " (Path(d)/'media.partial').write_bytes(b'part'); os._exit(17)", str(archive)], env=env)
                self.assertEqual(proc.returncode,17)
                p = next(archive.iterdir())
                leaf = p/'media.partial'
                if replace:
                    leaf.rename(root/'old')
                    leaf.write_bytes(b'mine')
                recover(db,[archive],lambda: None)
                db.commit()
                if replace:
                    self.assertEqual(leaf.read_bytes(),b'mine')
                else:
                    self.assertFalse(p.exists())

    def test_live_writer_is_not_recovered(self):
        with TemporaryDirectory() as tmp, sqlite3.connect(Path(tmp)/'ledger') as db:
            init(db)
            root = Path(tmp).resolve()
            with patch.dict(os.environ, PHOTOJETTY_STAGE_DB=str(root/'ledger')):
                with staging(root,'.photojetty-','media.partial') as d:
                    self.assertEqual(recover(db,[root],lambda: None), 1)
                    self.assertTrue((Path(d)/'media.partial').exists())

    def test_normal_exit_does_not_remove_foreign_entries(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, PHOTOJETTY_STAGE_DB=''):
            with staging(tmp,'.photojetty-','media.partial') as d:
                mine = Path(d)/'my-file'
                mine.write_text('mine')
            self.assertEqual(mine.read_text(),'mine')

    def test_locked_leaf_preserves_original_failure_and_retries_only_registered_file(self):
        with TemporaryDirectory() as tmp, sqlite3.connect(Path(tmp)/'ledger') as db:
            init(db)
            root = Path(tmp).resolve()
            with patch.dict(os.environ, PHOTOJETTY_STAGE_DB=str(root/'ledger')):
                with patch('os.unlink', side_effect=PermissionError('locked')):
                    with self.assertLogs('icloudpd', level='WARNING') as logs:
                        with self.assertRaisesRegex(RuntimeError, 'transfer'):
                            with staging(root, '.photojetty-', 'media.partial') as folder:
                                raise RuntimeError('transfer')
                    self.assertIn(Path(folder).name, logs.output[0])
                    self.assertEqual(recover(db, [root], lambda: None), 1)
                    self.assertEqual(db.execute('SELECT count(*) FROM download_scratch').fetchone(), (1,))
                    with self.assertRaises(PermissionError):
                        recover(db, [root], unittest.mock.Mock(side_effect=PermissionError()))
                self.assertEqual(recover(db, [root], lambda: None), 0)
                self.assertFalse(Path(folder).exists())
                self.assertFalse(db.execute('SELECT * FROM download_scratch').fetchall())

    def test_replaced_stage_or_file_stays_pending_until_identity_restored(self):
        for replace_directory in (True, False):
            with self.subTest(directory=replace_directory), TemporaryDirectory() as tmp, \
                    sqlite3.connect(Path(tmp)/'ledger') as db, \
                    patch.dict(os.environ, PHOTOJETTY_STAGE_DB=str(Path(tmp)/'ledger')):
                init(db)
                root = Path(tmp).resolve()
                status = StageState(managed=True)
                token = current.set(status)
                try:
                    with self.assertLogs('icloudpd', level='WARNING') as logs:
                        with staging(root, '.photojetty-', 'media.partial') as folder:
                            original = Path(folder) if replace_directory else Path(folder)/'media.partial'
                            saved = root/'saved'
                            original.rename(saved)
                            if replace_directory:
                                original.mkdir(mode=0o700)
                            foreign = Path(folder)/'media.partial'
                            foreign.write_bytes(b'foreign')
                    self.assertTrue(status.pending)
                    self.assertIn('已被替换', logs.output[0])
                    self.assertEqual(recover(db, [root], lambda: None), 1)
                    self.assertEqual(foreign.read_bytes(), b'foreign')
                    foreign.unlink()
                    if replace_directory:
                        original.rmdir()
                    saved.rename(original)
                    self.assertEqual(recover(db, [root], lambda: None), 0)
                    self.assertFalse(Path(folder).exists())
                finally:
                    current.reset(token)

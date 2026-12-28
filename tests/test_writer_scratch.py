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
from icloudpd.photojetty_stage import staging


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
                    recover(db,[root],lambda: None)
                    self.assertTrue((Path(d)/'media.partial').exists())

    def test_normal_exit_does_not_remove_foreign_entries(self):
        with TemporaryDirectory() as tmp, patch.dict(os.environ, PHOTOJETTY_STAGE_DB=''):
            with staging(tmp,'.photojetty-','media.partial') as d:
                mine = Path(d)/'my-file'
                mine.write_text('mine')
            self.assertEqual(mine.read_text(),'mine')

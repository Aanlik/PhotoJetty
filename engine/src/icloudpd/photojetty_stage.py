"""A private writer directory; never recursively remove unexpected contents."""
from contextlib import contextmanager, closing
import fcntl
import os
from pathlib import Path
import sqlite3
from tempfile import mkdtemp


@contextmanager
def staging(parent, prefix, filename):
    ledger = os.environ.get('PHOTOJETTY_STAGE_DB')
    path = Path(mkdtemp(dir=parent, prefix=prefix)).absolute()
    leaf = path / filename
    parent_stat = path.parent.stat()
    ds = path.stat()
    with leaf.open('xb') as f:
        fs = os.fstat(f.fileno())
    directory = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX)
        if ledger:
            with closing(sqlite3.connect(ledger)) as db, db:
                db.execute('INSERT INTO download_scratch VALUES(?,?,?,?,?,?,?,?,?)',
                           (str(path), ds.st_dev, ds.st_ino, parent_stat.st_dev, parent_stat.st_ino,
                            filename, fs.st_dev, fs.st_ino, os.getuid()))
        yield str(path)
    finally:
        try:
            if os.path.samestat(path.lstat(), ds) and os.path.samestat(path.parent.stat(), parent_stat):
                if os.path.lexists(leaf) and os.path.samestat(leaf.lstat(), fs):
                    leaf.unlink()
                if not any(path.iterdir()):
                    path.rmdir()
                    if ledger:
                        with closing(sqlite3.connect(ledger)) as db, db:
                            db.execute('DELETE FROM download_scratch WHERE path=?', (str(path),))
        except FileNotFoundError:
            pass
        finally:
            os.close(directory)

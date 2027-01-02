"""A private writer directory; never recursively remove unexpected contents."""
from contextlib import contextmanager, closing
from contextvars import ContextVar
from dataclasses import dataclass
import errno
import fcntl
import logging
import os
from pathlib import Path
import sqlite3
import stat
from tempfile import mkdtemp


# The same run can enter several staging contexts, including XMP and save-as.
@dataclass
class StageState:
    managed: bool
    pending: bool = False
    storage_failed: bool = False


current: ContextVar[StageState | None] = ContextVar('stage_state', default=None)
FATAL_STORAGE = {errno.EROFS, errno.ENOSPC, errno.EDQUOT, errno.EIO, errno.ENODEV}


def check_storage(error: OSError) -> None:
    # Standalone icloudpd skips the current file. PhotoJetty owns a
    # run-level summary and must stop a managed writer on volume failure.
    state = current.get()
    if state is not None and state.managed and error.errno in FATAL_STORAGE:
        raise error


class UnverifiedStage(OSError):
    """A registered directory no longer matches the private writer."""


def _finish(path, directory, ds, parent_stat, filename, fs):
    # Keep all unexpected entries intact, even when the original writer's
    # file is still present. Inspect and unlink through the locked descriptor.
    if not os.path.samestat(path.parent.stat(), parent_stat):
        raise UnverifiedStage("父目录已变化")
    if not os.path.samestat(os.fstat(directory), ds) or not os.path.samestat(path.lstat(), ds):
        raise UnverifiedStage("临时目录已被替换")
    names = os.listdir(directory)
    if names:
        if names != [filename]:
            raise UnverifiedStage("含未登记的文件")
        info = os.stat(filename, dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or not os.path.samestat(info, fs):
            raise UnverifiedStage("临时文件已被替换")
        os.unlink(filename, dir_fd=directory)
    if not os.path.samestat(path.lstat(), ds):
        raise UnverifiedStage("临时目录已被替换")
    path.rmdir()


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
            _finish(path, directory, ds, parent_stat, filename, fs)
            if ledger:
                with closing(sqlite3.connect(ledger)) as db, db:
                    db.execute('DELETE FROM download_scratch WHERE path=?', (str(path),))
        except (OSError, sqlite3.Error) as error:
            # The row stays registered for identity-checked recovery. Do not
            # mask the original transfer exception or undo a published file.
            state = current.get()
            if state is not None:
                state.pending = True
                if state.managed and isinstance(error, OSError) and error.errno in FATAL_STORAGE:
                    state.storage_failed = True
            reason = str(error) if isinstance(error, UnverifiedStage) else type(error).__name__
            if getattr(error, "errno", None) is not None:
                reason += f"，errno={error.errno}"
            logging.getLogger("icloudpd").warning(
                "临时目录清理失败，暂停本轮自动清理：%s（%s）", path.name, reason)
        finally:
            os.close(directory)

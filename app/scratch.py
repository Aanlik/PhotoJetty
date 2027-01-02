"""Recover only files registered by a former writer in a pinned archive directory."""
from contextlib import ExitStack
import errno
import fcntl
import os
from pathlib import Path
import stat


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS download_scratch(
        path TEXT PRIMARY KEY, device INTEGER, inode INTEGER, parent_device INTEGER,
        parent_inode INTEGER, leaf TEXT, file_device INTEGER, file_inode INTEGER, uid INTEGER)""")


def recover(db, roots, check):
    """Count unresolved in-scope rows, not just failed unlink calls."""
    pending = 0
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    for path,dev,ino,pdev,pino,leaf,fdev,fino,uid in db.execute('SELECT * FROM download_scratch').fetchall():
        p = Path(path)
        if not any(p.is_relative_to(r) for r in roots):
            continue
        pending += 1
        if uid != os.getuid() or Path(leaf).name != leaf or p.parent.resolve() != p.parent:
            continue
        check()
        with ExitStack() as handles:
            try:
                parent = os.open(p.parent, flags)
                handles.callback(os.close, parent)
                ps = os.fstat(parent)
                if (ps.st_dev, ps.st_ino) != (pdev, pino):
                    continue
                try:
                    d = os.open(p.name, flags, dir_fd=parent)
                except FileNotFoundError:
                    db.execute('DELETE FROM download_scratch WHERE path=?', (path,))
                    pending -= 1
                    continue
                handles.callback(os.close, d)
                st = os.fstat(d)
                if (st.st_dev,st.st_ino,st.st_uid,stat.S_IMODE(st.st_mode)) != (dev,ino,uid,0o700):
                    continue
                fcntl.flock(d, fcntl.LOCK_EX | fcntl.LOCK_NB)
                names = os.listdir(d)
                if names:
                    if names != [leaf]:
                        continue
                    file = os.stat(leaf, dir_fd=d, follow_symlinks=False)
                    if not stat.S_ISREG(file.st_mode) or (file.st_dev,file.st_ino,file.st_uid) != (fdev,fino,uid):
                        continue
            except (PermissionError, BlockingIOError, FileNotFoundError, NotADirectoryError):
                continue
            except OSError as error:
                if error.errno == errno.ELOOP:
                    continue
                raise
            # Do not catch mount or authorization failures from the guard.
            check()
            try:
                if not os.path.samestat(st, os.stat(p.name, dir_fd=parent, follow_symlinks=False)):
                    continue
                if names:
                    os.unlink(leaf, dir_fd=d)
                if not os.path.samestat(st, os.stat(p.name, dir_fd=parent, follow_symlinks=False)):
                    continue
                os.rmdir(p.name, dir_fd=parent)
            except OSError as error:
                if isinstance(error, (PermissionError, FileNotFoundError)) or error.errno in (errno.ENOTEMPTY, errno.EBUSY):
                    continue
                raise
            db.execute('DELETE FROM download_scratch WHERE path=?', (path,))
            pending -= 1
    return pending

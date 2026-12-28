"""Recover only files registered by a former writer in a pinned archive directory."""
import fcntl
import os
from pathlib import Path
import stat


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS download_scratch(
        path TEXT PRIMARY KEY, device INTEGER, inode INTEGER, parent_device INTEGER,
        parent_inode INTEGER, leaf TEXT, file_device INTEGER, file_inode INTEGER, uid INTEGER)""")


def recover(db, roots, check):
    for path,dev,ino,pdev,pino,leaf,fdev,fino,uid in db.execute('SELECT * FROM download_scratch').fetchall():
        p=Path(path)
        if uid!=os.getuid() or not any(p.is_relative_to(r) for r in roots):
            continue
        if Path(leaf).name!=leaf or p.parent.resolve()!=p.parent:
            continue
        check()
        flags=os.O_DIRECTORY|os.O_NOFOLLOW|os.O_RDONLY
        try:
            parent=os.open(p.parent,flags)
        except FileNotFoundError:
            continue
        try:
            ps=os.fstat(parent)
            if (ps.st_dev,ps.st_ino)!=(pdev,pino):
                continue
            try:
                d=os.open(p.name,flags,dir_fd=parent)
            except FileNotFoundError:
                db.execute('DELETE FROM download_scratch WHERE path=?',(path,))
                continue
            try:
                st=os.fstat(d)
                if (st.st_dev,st.st_ino,st.st_uid,stat.S_IMODE(st.st_mode))!=(dev,ino,uid,0o700):
                    continue
                try:
                    fcntl.flock(d, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    continue  # the original engine may outlive its web worker
                names=os.listdir(d)
                if names:
                    if names!=[leaf]:
                        continue
                    file=os.stat(leaf,dir_fd=d,follow_symlinks=False)
                    if not stat.S_ISREG(file.st_mode) or (file.st_dev,file.st_ino,file.st_uid)!=(fdev,fino,uid):
                        continue
                    check()
                    os.unlink(leaf,dir_fd=d)
                if os.path.samestat(st,os.stat(p.name,dir_fd=parent,follow_symlinks=False)):
                    os.rmdir(p.name,dir_fd=parent)
                db.execute('DELETE FROM download_scratch WHERE path=?',(path,))
            finally:
                os.close(d)
        finally:
            os.close(parent)

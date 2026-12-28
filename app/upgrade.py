"""Capture the state changed by the backup-identity migration before workers start."""
from contextlib import closing
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import TemporaryDirectory


def snapshot_before_upgrade(root: Path) -> None:
    ready = root / 'before-asset-index-v1'
    if ready.exists():
        if (ready.is_symlink() or not ready.is_dir() or
                (ready / 'complete').read_text(encoding='ascii') != '1\n'):
            raise RuntimeError('升级快照不完整，已停止启动。请核对原状态卷。')
        return
    db_files = [p for p in (root/'runtime.db', root/'notices.db') if p.exists()]
    configs = list(root.glob('*.toml'))
    with TemporaryDirectory(prefix='.asset-index-upgrade-', dir=root) as work:
        target = Path(work) / 'checkpoint'
        target.mkdir(mode=0o700)
        for path in db_files + configs:
            if path.is_symlink() or not path.is_file():
                raise OSError('升级快照遇到非普通文件')
            dst = target / path.name
            if path in db_files:
                with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as src, closing(sqlite3.connect(dst)) as out:
                    src.backup(out)
                    if out.execute('PRAGMA quick_check').fetchone() != ('ok',):
                        raise sqlite3.DatabaseError('升级快照未通过数据库检查')
            else:
                shutil.copyfile(path,dst)
            dst.chmod(0o600)
            with dst.open('rb') as saved:
                os.fsync(saved.fileno())
        with (target/'complete').open('x',encoding='ascii') as marker:
            marker.write('1\n')
            marker.flush()
            os.fsync(marker.fileno())
        for directory in (target,root):
            fd = os.open(directory,os.O_RDONLY|os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
            if directory == target:
                target.rename(ready)

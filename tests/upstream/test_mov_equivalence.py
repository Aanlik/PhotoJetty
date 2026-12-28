import os
import struct

from icloudpd.photojetty_inventory import Inventory, stamp


def box(kind, body):
    return struct.pack('>I4s', len(body)+8, kind)+body


def movie(timestamp, payload=b'abc', duration=7):
    def header(kind, length):
        return box(kind, struct.pack('>IIII', 0,timestamp,timestamp,duration)+bytes(length-16))
    return box(b'moov', header(b'mvhd',100)+box(b'trak',header(b'tkhd',84)+
        box(b'mdia',header(b'mdhd',24))))+box(b'mdat',payload)


def test_only_live_mov_timestamp_fields_are_ignored(tmp_path):
    path = tmp_path/'test.MOV'
    local = movie(123)
    path.write_bytes(local)
    fd = os.open(tmp_path,os.O_RDONLY)
    try:
        def compare(data, live=True):
            class Response:
                status_code=200
                headers={}
                def __enter__(self): return self
                def __exit__(self,*_): pass
                def iter_content(self,_):
                    for i in range(0,len(data),3):
                        yield data[i:i+3]
            return Inventory.compare_existing(None,fd,path.name,stamp(path),
                lambda sink: sink(len(data),lambda _: Response())==len(data),live_mov=live)
        assert compare(local)=='verified'
        assert compare(movie(124))=='equivalent'
        assert compare(movie(124),False)=='mismatch'
        assert compare(movie(124,b'abd'))=='mismatch'
        assert compare(movie(124,duration=8))=='mismatch'
    finally:
        os.close(fd)


def test_equivalence_stays_out_of_cleanup_proof_on_later_runs(tmp_path, monkeypatch):
    import sqlite3
    from types import SimpleNamespace
    from app import backup_conflicts as c

    path = tmp_path/'existing.MOV'
    path.write_bytes(movie(123))
    task = SimpleNamespace(identity='account',archive_root=None,folder='photos',
                           advanced=None,model_dump=lambda **_: {})
    database = tmp_path/'runtime.db'
    db = sqlite3.connect(database,isolation_level=None)
    c.init(db)
    zone = {'zoneName':'test'}
    resource = dict(zone=zone, volume=[1],asset='a',master='m',version='v',resource='r',
                    component='LivePhotoVersionSize:original',expected=path.stat().st_size)
    monkeypatch.setattr(Inventory,'guard',lambda self:None)

    def match(run, transfer):
        c.begin_scan(db,'primary',task,run)
        inv=Inventory(dict(db=str(database),run=run,volume=[1],roots=[str(tmp_path)],guard_fd=-1),zone)
        try:
            return inv.candidate(resource,path,False,transfer)
        finally:
            inv.close()
            c.finish_scan(db,run,'completed',False)

    assert match('initial',None)[2]['reason']=='pending_import'
    db.execute("UPDATE backup_conflict SET decision='mismatch',grouped=0")
    scope=('primary',task.identity,c.destination(task))
    keys=c.verification_candidates(db,scope,c.task_settings(task))
    assert len(keys)==1
    c.queue_verification(db,scope,keys,None)
    monkeypatch.setattr(Inventory,'compare_existing',lambda *a,**kw:'equivalent')
    assert match('verified',None)==(str(path),True,None)

    def forbidden(*a,**kw):
        raise AssertionError('unchanged file was streamed again')
    monkeypatch.setattr(Inventory,'compare_existing',forbidden)
    assert match('next',None)==(str(path),True,None)
    assert db.execute('SELECT verified FROM inventory_reference').fetchall()==[(0,)]
    assert db.execute('SELECT source FROM inventory_local').fetchall()==[('unknown',)]
    db.close()

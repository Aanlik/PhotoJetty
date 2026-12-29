import json
import sys
import pytest
from unittest import mock
from tests.test_xmp_conflicts import sync, shared, media_writer

def test_keep_incomplete_and_retry(tmp_path,monkeypatch,media_writer):
    summary=tmp_path/'summary.json'
    monkeypatch.setenv('PHOTOJETTY_SUMMARY_PATH',str(summary))
    (tmp_path/'test.JPG').write_bytes(b'old')
    (tmp_path/'test-5.JPG').write_bytes(b'!')
    with mock.patch('icloudpd.base.delete_photo') as remove:
        for _ in range(2):
            sync(tmp_path,shared((0,)),'--folder-structure','none')
            s=json.loads(summary.read_text())
            assert s['assets_failed']==1 and s['assets_existing']==0
            assert s['conflicts'][0]['actual']==1 and s['conflicts'][0]['expected']==5
            assert (tmp_path/'test-5.JPG').read_bytes()==b'!'
        remove.assert_not_called()

def test_xmp_incomplete(tmp_path,monkeypatch,media_writer):
    summary=tmp_path/'summary.json'
    monkeypatch.setenv('PHOTOJETTY_SUMMARY_PATH',str(summary))
    (tmp_path/'test.JPG').write_bytes(b'photo')
    with mock.patch('icloudpd.xmp_sidecar.generate_xml',side_effect=OSError('fixture')):
        sync(tmp_path,shared((0,)),'--folder-structure','none','--xmp-sidecar-only')
    s=json.loads(summary.read_text())
    assert s['assets_failed']==1 and s['conflicts'][0]['reason']=='xmp'

@pytest.mark.skipif(sys.platform != "darwin", reason="exercises the macOS hard-link fallback")
def test_no_hardlinks_does_not_clobber_a_racing_writer(tmp_path):
    import errno, logging
    from icloudpd.download import _publish_no_overwrite
    staging, destination = tmp_path/'temp',tmp_path/'final'
    staging.write_bytes(b'new')
    def race(*args):
        destination.write_bytes(b'other')
        raise OSError(errno.EOPNOTSUPP, 'no links')
    with mock.patch('icloudpd.download.os.link',side_effect=race):
        assert not _publish_no_overwrite(logging.getLogger(),str(staging),str(destination))
    assert destination.read_bytes()==b'other'


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="exercises Linux renameat2")
@pytest.mark.parametrize("use_destination_fd", [False, True])
def test_linux_publishes_by_rename_without_overwriting(tmp_path, use_destination_fd):
    import logging
    import os
    from icloudpd.download import _publish_no_overwrite

    destination_dir = tmp_path / "archive"
    destination_dir.mkdir()
    destination = destination_dir / "final.jpg"
    staging = tmp_path / "download.part"
    staging.write_bytes(b"verified photo")
    inode = staging.stat().st_ino
    directory_fd = os.open(destination_dir, os.O_RDONLY | os.O_DIRECTORY) if use_destination_fd else None
    target = destination.name if use_destination_fd else str(destination)
    try:
        with mock.patch("icloudpd.download.os.link", side_effect=AssertionError("unexpected hard link")):
            assert _publish_no_overwrite(logging.getLogger(), str(staging), target, destination_fd=directory_fd)
            assert not staging.exists()
            assert destination.stat().st_ino == inode
            staging.write_bytes(b"duplicate")
            assert not _publish_no_overwrite(logging.getLogger(), str(staging), target, destination_fd=directory_fd)
            assert not staging.exists()
            assert destination.stat().st_ino == inode
            assert destination.read_bytes() == b"verified photo"
    finally:
        if directory_fd is not None:
            os.close(directory_fd)


@pytest.mark.parametrize("change",[None,"local","version","racing_destination","revoked","zone"])
def test_versioned_save_as_at_download_point(tmp_path,monkeypatch,media_writer,change):
    import os, sqlite3, socket, threading
    from app import backup_conflicts as conflicts
    from types import SimpleNamespace
    root=tmp_path/'archive'; root.mkdir()
    summary=tmp_path/'summary.json'
    database=tmp_path/'runtime.db'
    db=sqlite3.connect(database,isolation_level=None)
    task=SimpleNamespace(identity='account',archive_root=None,advanced=None,folder='photos',
                         model_dump=lambda **_: {'folder':'photos'})
    conflicts.init(db)
    parent,child=socket.socketpair()
    def authorize():
        guards=0
        while parent.recv(1):
            guards+=1
            parent.sendall(b'-' if change=='revoked' and guards==2 else b'!')
    thread=threading.Thread(target=authorize,daemon=True); thread.start()
    initial=root/'test.JPG'; initial.write_bytes(b'old')
    suspect=root/'test-5.JPG'; suspect.write_bytes(b'!')
    items=shared((0,)); items[0]._asset_record['recordChangeTag']='v1'
    def run(id):
        conflicts.begin_scan(db,'primary',task,id)
        monkeypatch.setenv('PHOTOJETTY_INVENTORY',json.dumps(dict(db=str(database),run=id,
                           volume=[1,2,3],guard_fd=child.fileno(),roots=[str(root)])))
        monkeypatch.setenv('PHOTOJETTY_SUMMARY_PATH',str(summary))
        from tests.test_autodelete_integration import library
        current=library(*items)
        current.indexing_state_ignored=False
        if change=='zone' and id!='one':
            current.ensure_indexing_checked.side_effect=lambda: setattr(current,'zone_id',{'zoneName':'PrimarySync1'})
        sync(root,items,'--folder-structure','none',current=current)
        conflicts.finish_scan(db,id,'completed',False)
        return json.loads(summary.read_text())
    try:
        assert run('one')['assets_failed']==1
        record=conflicts.records(db,'primary',task)[0]
        assert record['can_save'] and record['asset']==items[0]._asset_record['recordName']
        assert conflicts.select_action(db,'primary',task,record['id'],'one','save')
        copy=root/f"PJ-copy-{record['id']}.JPG"
        if change=='local':
            suspect.unlink()
            suspect.write_bytes(b'?')
        elif change=='version':
            items[0]._asset_record['recordChangeTag']='v2'
        elif change=='racing_destination':
            copy.write_bytes(b'user')
        result=run('two')
        if change:
            assert result['assets_failed']==1
            original=next(r for r in conflicts.records(db,'primary',task,history=change in ('local','version','zone')) if r['id']==record['id'])
            assert original['decision']==('changed' if change in ('local','version','zone') else 'interrupted')
            assert copy.read_bytes()==b'user' if change=='racing_destination' else not copy.exists()
            assert suspect.read_bytes()==(b'?' if change=='local' else b'!')
            return
        assert result['assets_downloaded']==1
        assert conflicts.records(db,'primary',task,history=True)[0]['decision']=='saved'
        assert run('three')['assets_existing']==1
        assert initial.read_bytes()==b'old' and suspect.read_bytes()==b'!'
        assert (root/f"PJ-copy-{record['id']}.JPG").read_bytes()==b'photo'
        assert media_writer.call_count==1
    finally:
        child.close(); thread.join(2); parent.close(); db.close()


def test_inventory_shared_references_and_live_component(tmp_path,monkeypatch,media_writer):
    import sqlite3
    from types import SimpleNamespace
    from app import backup_conflicts as conflicts
    from tests.test_autodelete_integration import library
    from pyicloud_ipd.asset_version import AssetVersion
    from pyicloud_ipd.version_size import LivePhotoVersionSize
    task=SimpleNamespace(identity='account',archive_root=None,advanced=None,folder='archive',
                         model_dump=lambda **kwargs: {'folder':'archive'})
    root=tmp_path/'archive'; root.mkdir()
    database=tmp_path/'state.db'
    db=sqlite3.connect(database,isolation_level=None)
    conflicts.init(db)
    items=shared((0,1))
    for item in items:
        item._asset_record['recordChangeTag']='r1'
        item.versions[LivePhotoVersionSize.ORIGINAL]=AssetVersion(7,'https://example.invalid/live','com.apple.quicktime-movie','live')
    monkeypatch.setattr('icloudpd.photojetty_inventory.check_host',lambda fd: None)
    for run in ('first','second'):
        conflicts.begin_scan(db,'primary',task,run)
        monkeypatch.setenv('PHOTOJETTY_INVENTORY',json.dumps(dict(db=str(database),run=run,
                           volume=[1,2,3],guard_fd=-1,roots=[str(root)])))
        monkeypatch.setenv('PHOTOJETTY_SUMMARY_PATH',str(tmp_path/'summary'))
        current=library(*items); current.indexing_state_ignored=False
        sync(root,items,'--folder-structure','none',current=current)
        summary=json.loads((tmp_path/'summary').read_text())
        assert summary['assets_failed']==2
        assert summary['assets_existing']==0
        conflicts.finish_scan(db,run,'incomplete',False)
    refs=db.execute("SELECT resource,verified FROM inventory_reference WHERE path LIKE '%/test.JPG'").fetchall()
    assert {(json.loads(resource)['asset'],verified) for resource,verified in refs}=={('A0',1),('A1',0)}
    assert db.execute("SELECT count(DISTINCT master) FROM inventory_asset").fetchone()==(1,)
    assert not list(root.glob('*.MOV'))
    assert (root/'test.JPG').read_bytes()==b'photo'


def test_existing_foreign_xmp_preserved_and_classified(tmp_path,monkeypatch,media_writer):
    summary=tmp_path/'summary.json'
    monkeypatch.setenv('PHOTOJETTY_SUMMARY_PATH',str(summary))
    (tmp_path/'test.JPG').write_bytes(b'photo')
    target=tmp_path/'test.JPG.xmp'
    target.write_bytes(b'<user/>')
    sync(tmp_path,shared((0,)),'--folder-structure','none','--xmp-sidecar-only')
    s=json.loads(summary.read_text())
    assert target.read_bytes()==b'<user/>'
    assert s['assets_failed']==1 and s['conflicts'][0]['reason']=='xmp_preserved'


@pytest.mark.parametrize('mode',['backup','xmp'])
def test_revoke_at_final_publication_keeps_originals(tmp_path,monkeypatch,media_writer,mode):
    from icloudpd import photojetty_inventory
    marker=tmp_path/'other.JPG'; marker.write_bytes(b'other')
    summary=tmp_path/'summary'
    monkeypatch.setenv('PHOTOJETTY_SUMMARY_PATH',str(summary))
    with mock.patch.object(photojetty_inventory,'authorize_publication',side_effect=OSError('revoked')) as guard:
        flags=[]
        target=tmp_path/'test.JPG'
        if mode=='xmp':
            target.write_bytes(b'photo')
            flags=['--xmp-sidecar-only']
        sync(tmp_path,shared((0,)),'--folder-structure','none',*flags)
        guard.assert_called_once()
    assert marker.read_bytes()==b'other'
    assert not (tmp_path/'test.JPG.xmp').exists()
    assert target.read_bytes()==b'photo' if mode=='xmp' else not target.exists()
    assert json.loads(summary.read_text())['assets_failed']==1


@pytest.mark.parametrize('change',['none','suffix','same_size','version','unknown','during_publish','missing_version'])
def test_indexed_metadata_only(tmp_path,monkeypatch,media_writer,change):
    import sqlite3
    from types import SimpleNamespace
    from app import backup_conflicts as conflicts
    from tests.test_autodelete_integration import library
    root=tmp_path/'archive'; root.mkdir()
    database=tmp_path/'state.db'
    task=SimpleNamespace(identity='account',archive_root=None,advanced=None,folder='archive',
                         model_dump=lambda **kwargs: {'folder':'archive'})
    db=sqlite3.connect(database,isolation_level=None)
    conflicts.init(db)
    items=shared((0,))
    if change!='missing_version':
        items[0]._asset_record['recordChangeTag']='r1'
    else:
        items[0]._asset_record.pop('recordChangeTag',None)
    summary=tmp_path/'summary'
    spec=dict(db=str(database),run='first',volume=[1,2,3],guard_fd=-1,roots=[str(root)])
    monkeypatch.setenv('PHOTOJETTY_SUMMARY_PATH',str(summary))
    monkeypatch.setattr('icloudpd.photojetty_inventory.check_host',lambda fd: None)
    def run(*args):
        monkeypatch.setenv('PHOTOJETTY_INVENTORY',json.dumps(spec))
        current=library(*items); current.indexing_state_ignored=False
        sync(root,items,'--folder-structure','none',*args,current=current)
        return json.loads(summary.read_text())
    plain=root/'test.JPG'
    if change=='suffix':
        plain.write_bytes(b'other file')
    conflicts.begin_scan(db,'primary',task,'first')
    assert run()['assets_downloaded']==1
    conflicts.finish_scan(db,'first','completed',True)
    target=root/('test-5.JPG' if change=='suffix' else 'test.JPG')
    if change=='same_size':
        target.write_bytes(b'other')
    elif change=='version':
        items[0]._asset_record['recordChangeTag']='r2'
    elif change=='unknown':
        db.execute('DELETE FROM inventory_reference')
    elif change=='during_publish':
        monkeypatch.setattr('icloudpd.photojetty_inventory.check_host',lambda fd: target.write_bytes(b'raced'))
    before=list(db.iterdump())
    spec.update(run='metadata',metadata_scope=['primary','account',conflicts.destination(task)])
    result=run('--xmp-sidecar-only')
    assert before==list(db.iterdump())
    db.close()
    ok=change in ('none','suffix')
    assert result['assets_failed']==int(not ok)
    assert (root/(target.name+'.xmp')).exists()==ok
    assert target.read_bytes()==({'same_size':b'other','during_publish':b'raced'}.get(change,b'photo'))
    if change=='suffix':
        assert plain.read_bytes()==b'other file' and not (root/'test.JPG.xmp').exists()


def test_verified_asset_reused_when_only_record_change_tag_updates(tmp_path, monkeypatch, media_writer):
    import sqlite3
    from types import SimpleNamespace
    from app import backup_conflicts as conflicts
    from tests.test_autodelete_integration import library
    root = tmp_path / 'archive'
    root.mkdir()
    database = tmp_path / 'state.db'
    task = SimpleNamespace(identity='account', archive_root=None, advanced=None, folder='archive',
                           model_dump=lambda **kwargs: {'folder': 'archive'})
    db = sqlite3.connect(database, isolation_level=None)
    conflicts.init(db)
    items = shared((0,))
    items[0]._asset_record['recordChangeTag'] = '3m60'
    summary = tmp_path / 'summary.json'
    monkeypatch.setenv('PHOTOJETTY_SUMMARY_PATH', str(summary))
    monkeypatch.setattr('icloudpd.photojetty_inventory.check_host', lambda fd: None)

    def run(run_id):
        conflicts.begin_scan(db, 'primary', task, run_id)
        monkeypatch.setenv('PHOTOJETTY_INVENTORY', json.dumps(dict(
            db=str(database), run=run_id, volume=[1, 2, 3], guard_fd=-1, roots=[str(root)])))
        current = library(*items)
        current.indexing_state_ignored = False
        sync(root, items, '--folder-structure', 'none', current=current)
        conflicts.finish_scan(db, run_id, 'completed', False)
        return json.loads(summary.read_text())

    try:
        assert run('first')['assets_downloaded'] == 1
        items[0]._asset_record['recordChangeTag'] = '3m64'
        result = run('second')
        assert result['assets_failed'] == 0 and result['assets_existing'] == 1
        assert conflicts.records(db, 'primary', task) == []
        versions = [
            json.loads(raw)['version']
            for (raw,) in db.execute(
                "SELECT resource FROM inventory_reference WHERE path=?", (str(root / 'test.JPG'),)
            ).fetchall()
        ]
        assert versions == ['3m64']
    finally:
        db.close()

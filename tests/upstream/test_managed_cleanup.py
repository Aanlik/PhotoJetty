"""Offline managed cleanup: the mutation target is always a mock cloud or a temporary directory."""
import json
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import pytest
from app import backup_conflicts as c
from tests.test_xmp_conflicts import shared,sync,media_writer
from tests.test_autodelete_integration import library
from tests.test_prune import album


@pytest.fixture
def backup(tmp_path,monkeypatch,media_writer):
    root=tmp_path/'photos';root.mkdir()
    db=sqlite3.connect(tmp_path/'runtime.db',isolation_level=None); c.init(db)
    task=SimpleNamespace(identity='account',archive_root=None,advanced=None,folder='Photos',model_dump=lambda **_: {})
    monkeypatch.setattr('icloudpd.photojetty_inventory.check_host',lambda _:None)
    monkeypatch.setenv('PHOTOJETTY_SUMMARY_PATH',str(tmp_path/'summary'))
    n=0
    def run(items,rules,removed=(),hidden=(),*,xmp=True,limits=(),cloud_response=True):
        nonlocal n
        n+=1
        c.begin_scan(db,'primary',task,str(n))
        monkeypatch.setenv('PHOTOJETTY_INVENTORY',json.dumps(dict(db=str(tmp_path/'runtime.db'),run=str(n),
                   volume=[1,2,3],roots=[str(root)],guard_fd=-1,cleanup=rules)))
        current=library(*items); current.indexing_state_ignored=False;current.library_type='shared'
        current.recently_deleted=album(*removed); current.hidden=album(*hidden)
        with patch('icloudpd.base.delete_photo',return_value=cloud_response) as remove:
            flags = ('--xmp-sidecar',) if xmp else ()
            assert sync(root,items,'--folder-structure','none',*flags,*limits,current=current)==0
        c.finish_scan(db,str(n),'completed',False)
        return json.loads((tmp_path/'summary').read_text()),remove
    yield run,root,db,task
    db.close()


def assets():
    a,b=shared((0,))[0],shared((1,))[0]
    for name,asset in [('first.jpg',a),('second.jpg',b)]:
        asset._asset_record['recordChangeTag']='r1'
        asset._master_record['recordName']=name
        asset._master_record['fields']['filenameEnc']['value']=name
    return a,b


def test_partial_cleanup_emits_only_a_run_notice_and_keeps_files(backup):
    run, root, db, task = backup
    a, b = assets()
    rules = {'auto_delete': True}
    run([a, b], rules, xmp=False)
    partial, remove = run([b, a], rules, [a], xmp=False, limits=('--recent', '1'))
    assert partial['listing_complete']
    assert partial['cleanup_notice'] == '本轮云端清单不足以验证清理范围'
    assert partial['cleanup_held'] == 0
    assert c.records(db, 'primary', task) == []
    assert db.execute('SELECT count(*) FROM cleanup_absence').fetchone() == (0,)
    remove.assert_not_called()
    assert (root/'first.JPG').read_bytes() == b'photo'

    full, _ = run([a, b], rules, xmp=False)
    assert 'cleanup_notice' not in full
    assert c.records(db, 'primary', task) == []


def test_upgrade_archives_old_scope_notices_without_spending_file_approvals(backup):
    from icloudpd.photojetty_inventory import encode

    _, root, db, task = backup
    entries = [
        ('清理范围', '本轮清单不足以验证清理范围'),
        ('清理检查', '无法核实清单、文件或挂载状态'),
        ('同步删除本地文件', '未取得所需图库的完整清单，本轮不判断本地文件已失去引用'),
        ('隔离孤立文件', '未取得所需图库的完整清单，本轮不判断本地文件已失去引用'),
    ]
    old = [dict(reason='cleanup', rule=rule, detail=detail, asset=None, version=None,
                path=str(root), gate=rule, can_retry=True, cleanup_settings=c.task_settings(task))
           for rule, detail in entries]
    c.observe(db, 'primary', task, 'old-run', old)
    db.execute("UPDATE backup_conflict SET decision='retry'")  # Legacy releases queued run-wide notices.
    file_path = str(root/'old.JPG')
    list_path = 'list.txt · 第 2 行'
    settings = c.task_settings(task)
    file_record = dict(old[-1], asset='asset-a', version='rev', path=file_path, detail='需核验本地原件',
                       gate=encode([old[-1]['rule'],'asset-a','rev',file_path,'zone',[1,2,3],settings,None]))
    list_record = dict(file_record, asset='asset-b', rule='按清单删除', path=list_path,
                       gate=encode(['按清单删除','asset-b','rev',list_path,'zone',[1,2,3],settings,None]))
    c.observe(db, 'primary', task, 'old-run', [file_record, list_record])
    for row in c.records(db, 'primary', task)[:2]:
        assert c.select_action(db, 'primary', task, row['id'], row['run'], 'retry')

    c.init(db)
    assert {row['path']: row['decision'] for row in c.records(db, 'primary', task)} == {
        str(root/'old.JPG'): 'retry', 'list.txt · 第 2 行': 'retry',
    }
    assert db.execute("SELECT count(*) FROM backup_conflict WHERE archived=1 AND finished_at IS NOT NULL").fetchone() == (4,)
    assert db.execute('SELECT count(*) FROM cleanup_completed_gate').fetchone() == (0,)


@pytest.mark.parametrize('rules',[{'keep_icloud_recent_days':0},{'delete_after_download':True}])
def test_conflicted_item_never_blocks_clean_sibling_or_next_run(backup,rules):
    run,root,db,t=backup
    a,b=assets()
    (root/'first.JPG').write_bytes(b'wrong-size')
    (root/'first-5.JPG').write_bytes(b'!')
    s,remove=run([a,b],rules)
    assert s['assets_failed']==1 and s['assets_downloaded']==1 and s['cleanup_held']>=1
    assert [call.args[2]._asset_record['recordName'] for call in remove.call_args_list]==['A1']
    assert (root/'first.JPG').read_bytes()==b'wrong-size' and (root/'second.JPG').read_bytes()==b'photo'
    for _ in range(2):
        again,remove=run([a,b],rules)
        assert again['assets_existing']==1
        remove.assert_not_called()
    assert c.records(db,'primary',t)


@pytest.mark.parametrize('mode,xmp',[('auto_delete',False),('auto_delete',True),('prune_orphans',True)])
def test_local_absence_needs_two_scans_and_current_proofs(backup,mode,xmp):
    run,root,db,t=backup
    a,b=assets()
    rules={mode:True}
    run([a,b],rules,xmp=xmp)
    media,sidecar=root/'first.JPG',root/'first.JPG.xmp'
    assert media.exists() and sidecar.exists()==xmp
    if mode=='auto_delete':
        # Even two absences are not enough without a match in Recently Deleted.
        for _ in range(2):
            run([b],rules,xmp=False)
            assert media.exists()
    if not xmp:
        sidecar.write_bytes(b'untracked metadata')
    run([b],rules,[a],xmp=xmp); assert media.exists()
    # After turning off export, a previously tracked sidecar is still cleaned up.
    last,remove=run([b],rules,[a],xmp=mode=='prune_orphans')
    remove.assert_not_called()
    assert last['cleanup_held']==0 and not media.exists()
    if xmp:
        assert not sidecar.exists()
    else:
        assert sidecar.read_bytes()==b'untracked metadata'
    assert (root/'second.JPG').exists()
    if mode=='prune_orphans':
        assert next((root/'.icloudpd-pruned').rglob('first.JPG')).read_bytes()==b'photo'


@pytest.mark.parametrize('rules',[{'prune_orphans':True},{'delete_after_download':True}])
def test_other_cleanup_rules_still_require_xmp(backup,rules):
    run,root,db,t=backup
    a,b=assets()
    _,remove=run([a,b],rules,xmp=False)
    remove.assert_not_called()
    if rules.get('prune_orphans'):
        run([b],rules,[a],xmp=False)
        last,_=run([b],rules,[a],xmp=False)
        assert last['cleanup_held']==1
    assert (root/'first.JPG').exists() and not (root/'first.JPG.xmp').exists()


def test_manifest_requires_bound_choice_and_safe_recheck(backup):
    run,root,db,t=backup
    a,b=assets()
    (root/'list.txt').write_text('first.jpg\t5\n')
    rules={'delete_list':'list.txt','delete_list_allow_undated':True}
    result,remove=run([a,b],rules)
    assert result['assets_downloaded']==2 and result['cleanup_held']==1
    remove.assert_not_called()
    row=c.records(db,'primary',t)[0]
    assert c.select_action(db,'primary',t,row['id'],row['run'],'retry')
    _,remove=run([a,b],rules); remove.assert_called_once()
    assert remove.call_args.args[2]._asset_record['recordName']=='A0'

def test_changed_list_cannot_spend_old_approval(backup):
    run,root,db,t=backup
    a,b=assets();rules={'delete_list':'list.txt','delete_list_allow_undated':True}
    path=root/'list.txt';path.write_text('first.jpg\t5\n')
    run([a,b],rules)
    row=c.records(db,'primary',t)[0]
    assert c.select_action(db,'primary',t,row['id'],row['run'],'retry')
    path.write_text('# different revision\nfirst.jpg\t5\n')
    _,remove=run([a,b],rules);remove.assert_not_called()
    assert c.records(db,'primary',t)[0]['decision']=='open'


def test_local_cleanup_preserves_replaced_media_and_shared_references(backup):
    run,root,db,t=backup
    a,b=assets();rules={'auto_delete':True}
    run([a,b],rules,xmp=False)
    run([b],rules,[a],xmp=False)
    db.execute("""INSERT INTO inventory_reference SELECT 'another',account,destination,resource,path,stamp,verified,last_run
                  FROM inventory_reference WHERE substr(path,-9)='first.JPG' AND task='primary'""")
    s,_=run([b],rules,[a],xmp=False);assert s['cleanup_held'] and (root/'first.JPG').read_bytes()==b'photo'
    db.execute("DELETE FROM inventory_reference WHERE task='another'")
    run([b],rules,[a],xmp=False);assert (root/'first.JPG').exists()  # evidence improved, still not permission
    row=next(row for row in c.records(db,'primary',t) if row['reason']=='cleanup')
    assert not c.select_action(db,'primary',t,row['id'],row['run'],'retry')
    db.execute("UPDATE backup_conflict SET decision='retry' WHERE id=?",(row['id'],))
    held,_=run([b],rules,[a],xmp=False)  # Legacy queued retry cannot delete even the unchanged original.
    assert held['cleanup_held']==1 and held['files_deleted']==0
    assert (root/'first.JPG').read_bytes()==b'photo'
    row,=c.records(db,'primary',t)
    assert row['decision']=='open' and row['retry_revoked']
    assert c.select_action(db,'primary',t,row['id'],row['run'],'allow-delete')
    (root/'first.JPG').write_bytes(b'other')
    run([b],rules,[a],xmp=False);assert (root/'first.JPG').read_bytes()==b'other'


def test_legacy_local_retry_cannot_claim_at_the_execution_boundary(backup):
    from icloudpd.photojetty_cleanup import Cleanup
    from icloudpd.photojetty_inventory import stamp

    _,root,db,task = backup
    path=root/'untouched.JPG'
    path.write_bytes(b'original')
    inv=SimpleNamespace(db=db,run='next',scope=('primary',task.identity,c.destination(task)),
                        zone='z',volume=[],settings=c.task_settings(task),roots=[root],guard=lambda:None)
    cleanup=Cleanup(inv,{})
    assert not cleanup.ticket(c.LOCAL_DELETE,'asset','rev',path,require_choice=True)
    row, = c.records(db,'primary',task)
    db.execute("UPDATE backup_conflict SET decision='retry',excluded_run='previous' WHERE id=?",(row['id'],))
    held_before=cleanup.held
    cleanup.move_group(row['id'],[(path,stamp(path))],remove=True)
    assert path.read_bytes()==b'original'
    assert cleanup.held==held_before+1 and cleanup.done==0

@pytest.mark.parametrize("reply,confirmed", [
    ({"records":[{"recordName":"A0","fields":{"isDeleted":{"value":1}}}]},True),
    ({"records":[{"recordName":"A0","serverErrorCode":"CONFLICT"}]},False),
    ({"records":[{"recordName":"A1","fields":{"isDeleted":{"value":1}}}]},False),
    ({},False),
])
def test_managed_delete_requires_confirmation(reply,confirmed):
    from icloudpd.base import delete_photo
    from unittest.mock import Mock
    lib=Mock(service_endpoint="https://example.invalid",params={},zone_id={})
    lib.session.post.return_value.json.return_value=reply
    assert delete_photo(Mock(),lib,assets()[0],lambda _:"file",require_confirmation=True) is confirmed


def test_local_choice_withdrawal_wins_before_claim(backup):
    from icloudpd.photojetty_cleanup import Cleanup
    run,root,db,t=backup
    path=root/'untouched.JPG';path.write_bytes(b'photo')
    inv=SimpleNamespace(db=db,run='next',scope=('primary','account','dest'),zone='z',volume=[],settings={})
    worker=Cleanup(inv,{})
    assert not worker.ticket('rule','asset','rev',path,require_choice=True)
    db.execute("UPDATE backup_conflict SET decision='retry',excluded_run='previous'")
    permit=worker.ticket('rule','asset','rev',path)
    db.execute("UPDATE backup_conflict SET decision='open' WHERE id=?",(permit,))
    with patch.object(worker,'move_batch') as move:
        worker.move_group(permit,[(path,None)],remove=True)
        move.assert_not_called()
    assert path.read_bytes()==b'photo'

@pytest.fixture
def cleanup_batch(backup):
    from icloudpd.photojetty_cleanup import Cleanup
    from icloudpd.photojetty_inventory import stamp

    _, root, db, task = backup
    root = root.resolve()
    other = root.with_name('another-root')
    other.mkdir()
    inv = SimpleNamespace(db=db, run='next', scope=('primary', task.identity, c.destination(task)),
                          zone='z', volume=[], settings={}, roots=[root, other], guard=lambda: None)
    worker = Cleanup(inv, {})
    paths = [root/'live.JPG', other/'live.MOV', root/'live.JPG.xmp']
    for path, data in zip(paths, (b'photo', b'motion', b'metadata')):
        path.write_bytes(data)
    assert not worker.ticket('rule', 'asset', 'rev', paths[0], require_choice=True)
    db.execute("UPDATE backup_conflict SET decision='retry'")
    permit = worker.ticket('rule', 'asset', 'rev', paths[0])
    return worker, permit, [(path, stamp(path)) for path in paths]


@pytest.mark.parametrize('failure', ['source_changed', 'staged_changed', 'revoked'])
def test_cleanup_batch_interruption_before_commit_deletes_nothing(cleanup_batch, monkeypatch, caplog, failure):
    worker, permit, paths = cleanup_batch
    photo, live, xmp = [path for path, _ in paths]
    rename = os.rename

    def interrupt_after_move(name, *args, **kwargs):
        rename(name, *args, **kwargs)
        if failure == 'source_changed' and name == photo.name:
            live.write_bytes(b'changed')
        elif failure == 'staged_changed' and name == xmp.name:
            next((photo.parent/'.icloudpd-pruned').rglob(photo.name)).write_bytes(b'changed')

    def guard():
        if failure == 'revoked' and not photo.exists():
            raise PermissionError('revoked')

    monkeypatch.setattr(os, 'rename', interrupt_after_move)
    worker.inv.guard = guard
    with pytest.raises((ValueError, PermissionError)):
        worker.move_group(permit, paths, remove=True)

    assert worker.done == 0
    assert worker.quarantined == (3 if failure == 'staged_changed' else 1)
    manifests = [next((root/'.icloudpd-pruned').rglob('recovery.json')) for root in worker.inv.roots]
    assert manifests[0].parent.name == manifests[1].parent.name
    recovery = json.loads(manifests[0].read_text())
    assert [entry['original'] for entry in recovery] == [str(p) for p, _ in paths]
    assert all(Path(row['original']).exists() or Path(row['quarantined']).exists() for row in recovery)
    assert Path(recovery[0]['quarantined']).read_bytes() == (b'changed' if failure == 'staged_changed' else b'photo')
    assert str(manifests[0]) in caplog.text
    assert worker.db.execute('SELECT decision,claim FROM backup_conflict WHERE id=?', (permit,)).fetchone() == ('interrupted', None)


@pytest.mark.parametrize('fail_purge', [False, True])
def test_cleanup_batch_stages_every_component_before_purge(cleanup_batch, monkeypatch, caplog, fail_purge):
    worker, permit, paths = cleanup_batch
    unlink = os.unlink

    def check_purge(name, *args, **kwargs):
        if name != 'recovery.json':
            assert not any(path.exists() for path, _ in paths)
            if name == paths[0][0].name:
                assert all(list((path.parent/'.icloudpd-pruned').rglob(path.name)) for path, _ in paths)
            if fail_purge and name == paths[1][0].name:
                raise OSError('injected unlink failure')
        return unlink(name, *args, **kwargs)

    monkeypatch.setattr(os, 'unlink', check_purge)
    if fail_purge:
        with pytest.raises(OSError, match='injected unlink failure'):
            worker.move_group(permit, paths, remove=True)
        assert (worker.done, worker.quarantined) == (1, 2)
        assert '1 deleted, 2 left in quarantine' in caplog.text
        for (path, _), data in zip(paths[1:], (b'motion', b'metadata')):
            assert next((path.parent/'.icloudpd-pruned').rglob(path.name)).read_bytes() == data
        assert worker.db.execute('SELECT decision,claim FROM backup_conflict WHERE id=?', (permit,)).fetchone() == ('interrupted', None)
    else:
        worker.move_group(permit, paths, remove=True)
        assert not worker.db.execute("SELECT 1 FROM backup_conflict WHERE json_extract(observation,'$.reason')='cleanup_recovery'").fetchone()
        assert (worker.done, worker.quarantined) == (3, 0)
        assert all(not list((root/'.icloudpd-pruned').iterdir()) for root in worker.inv.roots)
        assert worker.db.execute('SELECT decision,claim FROM backup_conflict WHERE id=?', (permit,)).fetchone() == ('verified', None)


@pytest.mark.parametrize('restart_server', [False, True])
def test_cleanup_recovery_survives_worker_exit_before_any_log(backup, cleanup_batch, restart_server):
    from icloudpd.photojetty_cleanup import Cleanup

    _, root, db, task = backup
    worker, permit, paths = cleanup_batch
    reader = sqlite3.connect(root.parent/'runtime.db', isolation_level=None)
    pid = os.fork()
    if pid == 0:
        try:
            worker.inv.db = sqlite3.connect(root.parent/'runtime.db', isolation_level=None)
            child = Cleanup(worker.inv, {})
            observer = sqlite3.connect(root.parent/'runtime.db', isolation_level=None)
            rename = os.rename

            def stop_after_last_rename(name, *args, **kwargs):
                # Observe from another connection before touching the first file.
                row, = [r for r in c.records(observer, 'primary', task) if r['reason']=='cleanup_recovery']
                assert row['decision']=='running' and all(Path(p).is_file() for p in row['recovery_paths'])
                rename(name, *args, **kwargs)
                if name == paths[-1][0].name:
                    os._exit(73)

            with patch('os.rename', stop_after_last_rename):
                child.move_group(permit, paths, remove=True)
        except BaseException:
            import traceback
            traceback.print_exc()
        os._exit(74)

    _, status = os.waitpid(pid, 0)
    try:
        assert os.waitstatus_to_exitcode(status)==73
        assert not any(path.exists() for path, _ in paths)
        if restart_server:
            c.init(reader)
        else:
            c.finish_scan(reader, worker.inv.run, 'terminated', False)
        c.clear_history(reader, scope=worker.inv.scope)
        recovery, = [r for r in c.records(reader, 'primary', task) if r['reason']=='cleanup_recovery']
        assert recovery['decision']=='interrupted' and not recovery['can_retry']
        assert len(recovery['recovery_paths'])==2
        entries = json.loads(Path(recovery['recovery_paths'][0]).read_text())
        assert all(Path(entry['quarantined']).is_file() for entry in entries)
        key, run = recovery['id'], recovery['run']
        assert not c.select_action(reader, 'another-task', task, key, run, 'acknowledge-recovery')
        assert not c.select_action(reader, 'primary', task, key, run, 'retry')
        assert c.select_action(reader, 'primary', task, key, run, 'acknowledge-recovery')
        assert all(r['reason']!='cleanup_recovery' for r in c.records(reader, 'primary', task))
        assert all(Path(entry['quarantined']).is_file() for entry in entries)
    finally:
        reader.close()


def test_imported_archive_is_grouped_without_granting_ownership(backup):
    run,root,db,t=backup
    a,b=assets()
    old=root/'first.JPG';old.write_bytes(b'other')  # Same length is not proof.
    for _ in range(2):
        summary,delete=run([a,b],{})
        assert summary['assets_failed']==0 and summary['assets_pending_import']==1
        assert c.count(db,'primary',t)==0 and c.pending_imports(db,'primary',t)==1
        assert old.read_bytes()==b'other' and (root/'second.JPG').read_bytes()==b'photo'
        delete.assert_not_called()
        # Simulate the pre-upgrade row; the next scan reclassifies it in place.
        if _==0:
            db.execute('UPDATE backup_conflict SET grouped=0')
    rows=c.records(db,'primary',t,imports=True)
    assert len(rows)==1 and c.records(db,'primary',t)==[]
    assert not db.execute('SELECT verified FROM inventory_reference WHERE path=?',(str(old),)).fetchone()[0]
    old.write_bytes(b'again')
    for _ in range(2):
        summary,delete=run([a,b],{})
        assert summary['assets_failed']==1 and c.pending_imports(db,'primary',t)==0
        delete.assert_not_called()

@pytest.mark.parametrize('method',['single','all','previous_keep'])
def test_dismiss_import_is_durable_without_accepting_file(backup,method):
    run,root,db,t=backup
    a,b=assets()
    p=root/'first.JPG';p.write_bytes(b'other')
    run([a,b],{})
    row,=c.records(db,'primary',t,imports=True)
    scope=('primary',t.identity,c.destination(t))
    if method=='all':
        assert c.dismiss_imports(db,('other',*scope[1:]),row['id'])==0
        assert c.dismiss_imports(db,scope,row['id']-1)==0
        assert c.dismiss_imports(db,scope,row['id'])==1
    else:
        if method=='previous_keep':
            assert c.select_action(db,'primary',t,row['id'],row['run'],'keep')
        assert c.select_action(db,'primary',t,row['id'],row['run'],'dismiss')
    assert not c.select_action(db,'primary',t,row['id'],row['run'],'save')
    for _ in range(2):
        summary,delete=run([a,b],{})
        assert c.pending_imports(db,'primary',t)==c.count(db,'primary',t)==summary['assets_failed']==0
        assert c.records(db,'primary',t,imports=True)==[]
        assert p.read_bytes()==b'other'
        delete.assert_not_called()
    p.write_bytes(b'again')
    summary,delete=run([a,b],{})
    assert summary['assets_failed']==1 and c.records(db,'primary',t)[0]['decision']=='open'
    delete.assert_not_called()


@pytest.mark.parametrize('data,result',[(b'photo','verified'),(b'other','mismatch')])
def test_verify_existing_compares_bytes_without_republishing(backup,data,result):
    run,root,db,task=backup
    a,b=assets()
    original=root/'first.JPG'
    original.write_bytes(data)
    stat=original.stat()
    run([a,b],{},xmp=False)
    row,=c.records(db,'primary',task,imports=True)
    assert row['can_verify']
    if result=='verified':
        scope=('primary',task.identity,c.destination(task))
        ids=c.verification_candidates(db,scope,c.task_settings(task))
        assert ids==[row['id']]
        c.queue_verification(db,scope,ids,None)
    else:
        assert c.select_action(db,'primary',task,row['id'],row['run'],'verify')
    summary,remove=run([a,b],{},xmp=False)
    remove.assert_not_called()
    assert summary['assets_existing']==(2 if result=='verified' else 1)
    assert summary['assets_downloaded']==0
    assert original.read_bytes()==data
    after=original.stat()
    assert (after.st_ino,after.st_ctime_ns)==(stat.st_ino,stat.st_ctime_ns)
    assert not list(root.glob('PJ-copy-*'))
    observed,=c.records(db,'primary',task,history=result=='verified')
    assert observed['decision']==result
    assert db.execute('SELECT verified FROM inventory_reference WHERE path=?',(str(original),)).fetchone()[0]==(result=='verified')
    if result=='verified':
        assert c.clear_history(db,scope=('primary',task.identity,c.destination(task)))==1
        assert not c.records(db,'primary',task)
        summary,_=run([a,b],{},xmp=False)
        assert summary['assets_existing']==2


def test_verify_existing_rejects_replacement_after_approval(backup,media_writer):
    run,root,db,task=backup
    a,b=assets()
    original=root/'first.JPG'
    original.write_bytes(b'photo')
    run([a,b],{},xmp=False)
    row,=c.records(db,'primary',task,imports=True)
    assert c.select_action(db,'primary',task,row['id'],row['run'],'verify')
    original.write_bytes(b'other')
    media_writer.reset_mock()
    run([a,b],{},xmp=False)
    media_writer.assert_not_called()
    assert original.read_bytes()==b'other'
    assert not db.execute('SELECT 1 FROM inventory_reference WHERE path=? AND verified=1',(str(original),)).fetchone()


def test_expired_cleanup_history_does_not_replay_spent_gate(backup):
    from icloudpd.photojetty_cleanup import Cleanup
    run,root,db,t=backup
    inv=SimpleNamespace(db=db,run='current',scope=('primary','account','dest'),zone='z',volume=[],settings={})
    worker=Cleanup(inv,{})
    path=root/'first.JPG'
    assert not worker.ticket('rule','asset','rev',path,require_choice=True)
    db.execute("UPDATE backup_conflict SET decision='retry'")
    permit=worker.ticket('rule','asset','rev',path)
    assert worker.claim_ticket(permit)
    worker.finish_ticket(permit, 'isolated')
    db.execute("UPDATE backup_conflict SET finished_at=1")
    inv.run='new'
    c.prune_history(db,1)
    assert not worker.ticket('rule','asset','rev',path)
    assert db.execute("SELECT count(*) FROM cleanup_completed_gate").fetchone()[0]==1

def test_legacy_rows_do_not_inflate_active_conflicts_or_block_batch_verification(backup):
    run,root,db,t=backup
    a,b=assets()
    (root/'first.JPG').write_bytes(b'photo')
    (root/'second.JPG').write_bytes(b'photo')
    run([a,b],{},xmp=False)
    db.execute("UPDATE backup_conflict SET grouped=0,decision='keep',keep=1")
    for _ in range(2):
        summary,_=run([a,b],{},xmp=True)
        assert summary['listing_complete'] and summary['assets_failed']==0
        assert summary['assets_pending_import']==2
        assert c.count(db,'primary',t)==0
        assert len(c.records(db,'primary',t,history=True))==2
    # Return to the original exact observation; do not replay the old keep decision.
    summary,_=run([a,b],{},xmp=False)
    assert summary['assets_pending_import']==2 and c.count(db,'primary',t)==0
    scope=('primary',t.identity,c.destination(t))
    ids=c.verification_candidates(db,scope,c.task_settings(t))
    assert len(ids)==2
    c.queue_verification(db,scope,ids,'5')
    assert c.pending_imports(db,'primary',t)==c.count(db,'primary',t)==0
    assert len(c.records(db,'primary',t,queued=True))==2
    summary,_=run([a,b],{},xmp=False)
    assert summary['assets_pending_import']==2 and summary['assets_failed']==0
    summary,delete=run([a,b],{},xmp=False)
    assert summary['assets_pending_import']==summary['assets_failed']==0
    assert summary['assets_existing']==2 and summary['assets_downloaded']==0
    assert not c.records(db,'primary',t,queued=True)
    delete.assert_not_called()


@pytest.mark.parametrize('change', [
    None, 'replace', 'shared', 'active', 'withdraw', 'withdraw_at_claim', 'same_run', 'partial', 'no_recent',
])
def test_local_conflict_one_file_approval(backup, caplog, monkeypatch, change):
    run, root, db, task = backup
    a, b = assets()
    rules = {'auto_delete': True}
    run([a,b], rules)
    media = root/'first.JPG'
    (root/'first.JPG.xmp').unlink()
    # A later cloud revision also points to the same proven original file.
    db.execute("""INSERT INTO inventory_reference SELECT task,account,destination,
                  json_set(resource,'$.version','older'),path,stamp,verified,last_run
                  FROM inventory_reference WHERE path=?""", (str(media),))
    run([b], rules, [a], xmp=False)
    held, _ = run([b], rules, [a], xmp=False)
    assert media.exists() and held['cleanup_held']==1
    row, = c.records(db, 'primary', task)
    assert row['can_allow_delete']
    assert '已登记的 XMP 缺失' in row['detail'] and '原件登记版本冲突' in row['detail']
    assert c.select_action(db, 'primary', task, row['id'], row['run'], 'allow-delete',
                           active_run='4' if change=='same_run' else None)

    if change=='replace':
        media.write_bytes(b'new user file')
    elif change=='shared':
        db.execute("""INSERT INTO inventory_reference SELECT 'other',account,destination,
                       resource,path,stamp,verified,last_run FROM inventory_reference
                       WHERE path=? LIMIT 1""", (str(media),))
    elif change=='withdraw':
        assert c.select_action(db, 'primary', task, row['id'], row['run'], 'open')
    elif change=='withdraw_at_claim':
        from icloudpd.photojetty_cleanup import Cleanup
        claim = Cleanup.claim_ticket
        def withdraw_before_claim(self, permit, **options):
            assert c.select_action(db,'primary',task,row['id'],row['run'],'open',active_run='4')
            return claim(self,permit,**options)
        monkeypatch.setattr(Cleanup,'claim_ticket',withdraw_before_claim)
    with caplog.at_level('INFO'):
        outcome, remove = run([b], rules, [] if change=='no_recent' else [a], [a] if change=='active' else (),
                              xmp=False, limits=('--recent', '1') if change=='partial' else ())
    remove.assert_not_called()
    assert (root/'second.JPG').read_bytes()==b'photo'
    assert (root/'second.JPG.xmp').exists()
    if change is None:
        assert not media.exists() and outcome['files_deleted']==1
        assert 'Deleted ' in caplog.text and '(单文件放行)' in caplog.text
        assert c.records(db, 'primary', task)==[]
    else:
        assert media.exists() and outcome['files_deleted']==0
        if change in ('same_run','partial'):
            assert c.records(db, 'primary', task)[0]['decision']=='allow_delete'
            later,_=run([b],rules,[a],xmp=False)
            assert not media.exists() and later['files_deleted']==1
        else:
            assert all(r['decision']!='allow_delete' for r in c.records(db, 'primary', task))
            assert outcome['cleanup_held']==1


def test_allow_delete_is_not_a_group_or_task_override(backup):
    run, root, db, task = backup
    a,b = assets()
    third = shared((2,))[0]
    third._master_record['recordName'] = 'third.jpg'
    third._master_record['fields']['filenameEnc']['value'] = 'third.jpg'
    rules = {'auto_delete': True}
    run([a,b,third], rules)
    # One conflict has a retained XMP for an older revision; the other has a missing sidecar.
    db.execute("""UPDATE inventory_reference SET resource=json_set(resource,'$.version','older')
                  WHERE path=?""", (str(root/'first.JPG.xmp'),))
    (root/'second.JPG.xmp').unlink()
    for _ in range(2):
        run([third],rules,[a,b],xmp=False)
    rows = {Path(r['path']).name:r for r in c.records(db,'primary',task)}
    first = rows['first.JPG']
    assert c.select_action(db,'primary',task,first['id'],first['run'],'allow-delete')
    result, delete = run([third],rules,[a,b],xmp=False)
    delete.assert_not_called()
    assert result['files_deleted']==1 and result['cleanup_held']==1
    assert (root/'first.JPG.xmp').is_file() and not (root/'first.JPG').exists()
    assert (root/'second.JPG').is_file() and (root/'third.JPG').is_file()
    row, = c.records(db,'primary',task)
    assert row['id']==rows['second.JPG']['id'] and row['decision']=='open'
    for choice in ['allow-delete','retry']:
        assert not c.select_action(db,'primary',task,first['id'],first['run'],choice)


def test_local_batch_logs_each_confirmed_deletion_and_hold(backup, caplog):
    run, root, db, task = backup
    a,b = assets()
    third = shared((2,))[0]
    third._master_record['recordName'] = 'third.jpg'
    third._master_record['fields']['filenameEnc']['value'] = 'third.jpg'
    rules = {'auto_delete': True}
    run([a,b,third], rules)
    (root/'first.JPG.xmp').unlink()
    run([third], rules, [a,b], xmp=False)
    with caplog.at_level('INFO'):
        summary,_=run([third],rules,[a,b],xmp=False)
    assert summary['files_deleted']==2 and summary['cleanup_held']==1
    assert 'Cleanup held: ' in caplog.text and '已登记的 XMP 缺失' in caplog.text
    assert f'Deleted {root / "second.JPG"}' in caplog.text
    assert f'Deleted {root / "second.JPG.xmp"}' in caplog.text


def test_local_cleanup_ignores_stale_inode_reuse_and_cleans_refs(backup):
    run, root, db, task = backup
    a, b = assets()
    rules = {'auto_delete': True}
    run([a, b], rules, xmp=False)
    media = root / 'first.JPG'
    raw_stamp, = db.execute(
        "SELECT stamp FROM inventory_reference WHERE path=?", (str(media),)
    ).fetchone()
    db.execute(
        """INSERT INTO inventory_reference
           SELECT 'stale-task',account,destination,json_set(resource,'$.asset','GONE'),
                  ?,stamp,1,'old'
           FROM inventory_reference WHERE path=?""",
        (str(root / 'already-deleted.JPG'), str(media)),
    )
    run([b], rules, [a], xmp=False)
    summary, _ = run([b], rules, [a], xmp=False)
    assert summary['cleanup_held'] == 0 and summary['files_deleted'] == 1
    assert not media.exists()
    assert db.execute(
        "SELECT 1 FROM inventory_reference WHERE task='primary' AND path=? AND stamp=?",
        (str(media), raw_stamp),
    ).fetchone() is None


@pytest.mark.parametrize('gap', ['no_recent', 'disabled', 'settings_change'])
def test_local_delete_needs_consecutive_eligible_scans(backup, gap):
    run, root, db, task = backup
    a, b = assets()
    rules = {'auto_delete': True}
    run([a,b], rules, xmp=False)
    run([b], rules, [a], xmp=False)
    if gap == 'no_recent':
        run([b], rules, xmp=False)
    elif gap == 'disabled':
        run([a,b], {}, xmp=False)
    else:
        c.revoke_cleanup_approvals(db, 'primary')
    run([b], rules, [a], xmp=False)
    assert (root/'first.JPG').read_bytes() == b'photo'
    run([b], rules, [a], xmp=False)
    assert not (root/'first.JPG').exists()


def test_legacy_combined_local_rules_do_not_move_files(backup):
    run, root, db, task = backup
    a, b = assets()
    rules = {'auto_delete': True, 'prune_orphans': True}
    run([a,b], rules)
    for _ in range(2):
        result, _ = run([b], rules, [a])
        assert '只能选择一种' in result['cleanup_notice']
    assert (root/'first.JPG').exists() and (root/'first.JPG.xmp').exists()


def test_private_directory_failure_defers_managed_deletion(backup):
    run, root, db, task = backup
    a, b = assets()
    original = os.rmdir
    refused = []

    def locked(path, *args, **kwargs):
        if not refused and Path(path).name.startswith('.photojetty-'):
            refused.append(path)
            raise PermissionError('locked')
        return original(path, *args, **kwargs)

    with patch('os.rmdir', locked):
        result, remove = run([a, b], {'delete_after_download': True})
    assert refused and result['assets_downloaded'] == 2
    assert result['cleanup_notice'] and not result['inventory_complete']
    assert (root/'second.JPG').read_bytes() == b'photo'
    remove.assert_not_called()


@pytest.mark.parametrize('mode', ['auto_delete', 'prune_orphans'])
@pytest.mark.parametrize('restored', [True, False])
def test_staging_gap_restarts_both_confirmations(backup, monkeypatch, mode, restored):
    from app import scratch
    run, root, db, task = backup
    scratch.init(db)
    monkeypatch.setenv('PHOTOJETTY_STAGE_DB', str(root.parent/'runtime.db'))
    a, b = assets()
    third = shared((2,))[0]
    third._master_record['recordName'] = 'third.jpg'
    third._master_record['fields']['filenameEnc']['value'] = 'third.jpg'
    rules = {mode: True}
    media = root/'first.JPG'
    run([a, b], rules)
    run([b], rules, [a])
    assert media.exists()
    with patch('os.rmdir', side_effect=PermissionError('locked')):
        result, _ = run(([a] if restored else []) + [b, third], rules, [] if restored else [a])
    assert result['cleanup_notice'] and media.exists()
    assert not db.execute('SELECT 1 FROM cleanup_baseline').fetchone()
    if restored:
        assert not db.execute('SELECT 1 FROM cleanup_absence').fetchone()
    assert scratch.recover(db, [root], lambda: None) == 0
    run([b, third], rules, [a])
    assert media.exists()
    last, _ = run([b, third], rules, [a])
    assert not media.exists()
    assert last['files_deleted' if mode == 'auto_delete' else 'files_quarantined'] > 0


def test_foreign_staging_files_hold_cloud_deletion(backup, monkeypatch, caplog):
    from app import scratch
    from icloudpd import photojetty_stage
    run, root, db, task = backup
    scratch.init(db)
    monkeypatch.setenv('PHOTOJETTY_STAGE_DB', str(root.parent/'runtime.db'))
    create = photojetty_stage.mkdtemp
    foreign = []

    def unexpected(**kwargs):
        path = create(**kwargs)
        foreign.append(Path(path)/'new.file')
        foreign[-1].write_bytes(b'keep')
        return path

    with patch.object(photojetty_stage, 'mkdtemp', unexpected):
        result, remove = run(list(assets()), {'delete_after_download': True})
    remove.assert_not_called()
    assert result['cleanup_notice'] and not result['inventory_complete']
    assert '临时目录清理失败' in caplog.text
    assert len(foreign) == scratch.recover(db, [root], lambda: None) > 0
    for entry in foreign:
        assert entry.read_bytes() == b'keep'
        entry.unlink()
    assert scratch.recover(db, [root], lambda: None) == 0
    assert not db.execute('SELECT 1 FROM download_scratch').fetchone()
    third = shared((2,))[0]
    third._asset_record["recordChangeTag"] = "r1"
    third._master_record['recordName'] = 'third.jpg'
    third._master_record['fields']['filenameEnc']['value'] = 'third.jpg'
    normal, remove = run([*assets(), third], {'delete_after_download': True})
    assert 'cleanup_notice' not in normal
    assert [call.args[2]._asset_record['recordName'] for call in remove.call_args_list] == ['A2']


def test_positive_sighting_during_partial_scan_revokes_prior_absence(backup):
    run, root, db, task = backup
    a, b = assets()
    rules = {'auto_delete': True}
    run([a, b], rules)
    run([b], rules, [a])
    run([a, b], rules, limits=('--recent', '1'))
    assert not db.execute('SELECT 1 FROM cleanup_absence').fetchone()
    first, _ = run([b], rules, [a])
    assert first['files_deleted'] == 0 and (root/'first.JPG').exists()
    run([b], rules, [a])
    assert not (root/'first.JPG').exists()

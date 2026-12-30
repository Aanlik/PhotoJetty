"""Exercise conflict recovery with an offline library and real temporary files."""
import io
import json
import os
import sqlite3
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from requests import Response

from app import backup_conflicts as conflicts
from icloudpd.photojetty_cleanup import Cleanup
from icloudpd.photojetty_inventory import stamp
from test_managed_cleanup import assets, backup, media_writer


def scope_for(task):
    return ('primary',task.identity,conflicts.destination(task))


def history(db,task):
    return conflicts.records(db,'primary',task,history=True)


@pytest.mark.parametrize('occupied',[True,False])
def test_saved_conflict_reopens_and_reports_existing_copy(backup, occupied):
    run,root,db,task=backup
    a,b=assets()
    original=root/'first.JPG'
    original.write_bytes(b'old')
    suspect=root/'first-5.JPG'
    suspect.write_bytes(b'!')
    def scan():
        result,remove=run([a,b],{},xmp=False)
        remove.assert_not_called()
        assert original.read_bytes()==b'old' and suspect.read_bytes()==b'!'
        return result
    scan()
    row,=conflicts.records(db,'primary',task)
    assert conflicts.select_action(db,'primary',task,row['id'],row['run'],'save')
    target=root/f"PJ-copy-{row['id']}.JPG"
    if occupied:
        target.write_bytes(b'user')
        assert scan()['assets_failed']==1
        blocked,=conflicts.records(db,'primary',task)
        assert blocked['interrupted_state']=='copy_occupied' and blocked['copy_path']==str(target)
        assert target.read_bytes()==b'user'
    else:
        assert scan()['assets_failed']==0
        assert target.read_bytes()==b'photo'
        assert conflicts.clear_history(db,scope=scope_for(task))==1
    target.rename(root/'moved.JPG')
    assert scan()['assets_failed']==1
    row,=conflicts.records(db,'primary',task)
    assert row['decision']=='open' and not target.exists()


def test_linked_batch_survives_process_exit_and_has_one_acknowledgement(backup):
    _,root,db,task=backup
    root=root.resolve()
    scope=scope_for(task)
    inv=SimpleNamespace(db=db,run='r1',scope=scope,zone={'name':'z'},volume=[1,2,3],
                        settings=conflicts.task_settings(task),roots=[root],guard=lambda:None)
    worker=Cleanup(inv,{})
    path=root/'live.JPG'
    path.write_bytes(b'photo')
    rule='隔离未认领文件'
    worker.ticket(rule,None,None,path,require_choice=True,evidence=stamp(path))
    row,=conflicts.records(db,'primary',task)
    assert conflicts.select_action(db,'primary',task,row['id'],row['run'],'retry')
    inv.run='r2'
    pid=os.fork()
    if pid==0:
        inv.db=sqlite3.connect(root.parent/'runtime.db',isolation_level=None)
        child=Cleanup(inv,{})
        permit=child.ticket(rule,None,None,path,require_choice=True,evidence=stamp(path))
        rename=os.rename
        def stop(*args,**kwargs):
            rename(*args,**kwargs)
            os._exit(73)
        with patch('os.rename',stop):
            child.move_group(permit,[(path,stamp(path))],remove=False)
        os._exit(74)
    assert os.waitstatus_to_exitcode(os.waitpid(pid,0)[1])==73
    conflicts.init(db)
    batch,=conflicts.recovery_records(db)
    assert batch['run']=='r2'
    manifest=Path(batch['recovery_paths'][0])
    saved=Path(json.loads(manifest.read_text())[0]['quarantined'])
    assert saved.read_bytes()==b'photo'
    assert not conflicts.acknowledge_recovery(db,row['id'],'r2')
    assert conflicts.acknowledge_recovery(db,batch['id'],batch['run'])
    assert conflicts.recovery_count(db)==0
    assert db.execute('SELECT decision,archived FROM backup_conflict WHERE id=?',(row['id'],)).fetchone()==('changed',1)
    assert saved.read_bytes()==b'photo'


def test_replaced_list_retires_approval_only_after_valid_read(backup):
    run,root,db,task=backup
    a,b=assets()
    rules={'delete_list':'list.txt','delete_list_allow_undated':True}
    path=root/'list.txt'
    path.write_text('first.jpg\t5\n')
    def scan():
        return run([a,b],rules)[1]
    def pending():
        return sum(row["decision"]=="retry" for row in conflicts.records(db,"primary",task))
    scan().assert_not_called()
    row,=conflicts.records(db,'primary',task)
    assert conflicts.select_action(db,'primary',task,row['id'],row['run'],'retry')
    assert pending()==1
    with patch('icloudpd.base.read_delete_list',side_effect=OSError('offline fixture unreadable')):
        scan().assert_not_called()
    assert pending()==1
    path.write_text('second.jpg\t5\n')
    scan().assert_not_called()
    assert pending()==0
    assert '已失效' in history(db,task)[0]['detail']
    path.write_text('first.jpg\t5\n')
    scan().assert_not_called()
    fresh=next(r for r in conflicts.records(db,'primary',task) if r['asset']=='A0')
    assert conflicts.select_action(db,'primary',task,fresh['id'],fresh['run'],'retry')
    assert pending()==1
    scan().assert_called_once()
    assert pending()==0
    done=next(r for r in history(db,task) if r['id']==fresh['id'])
    assert done['run']=='5' and done['cleanup_outcome']=='cloud_deleted'


@pytest.mark.parametrize('new_revision',[False,True])
def test_download_recovery_retires_exact_or_superseded_failure(backup,media_writer,monkeypatch,new_revision):
    run,root,db,task=backup
    asset,_=assets()
    original_writer=media_writer.side_effect
    def gone(*_):
        response=Response()
        response.status_code=410
        response.raw=io.BytesIO(b'')
        return response
    monkeypatch.setattr('time.sleep',lambda *_:None)
    media_writer.side_effect=gone
    assert run([asset],{},xmp=False)[0]['assets_failed']==1
    old,=conflicts.records(db,'primary',task)
    if new_revision:
        asset._asset_record['recordChangeTag']='r2'
        assert run([asset],{},xmp=False)[0]['assets_failed']==1
        assert len(conflicts.records(db,'primary',task))==2
    media_writer.side_effect=original_writer
    assert run([asset],{},xmp=False)[0]['assets_failed']==0
    assert (root/'first.JPG').read_bytes()==b'photo'
    assert conflicts.records(db,'primary',task)==[]
    prior=next(r for r in history(db,task) if r['id']==old['id'])
    assert prior['decision']==('changed' if new_revision else 'verified')
    if new_revision:
        assert prior['run']==old['run']


def test_cloud_request_without_confirmation_keeps_executing_run_and_never_replays(backup):
    run,root,db,task=backup
    a,b=assets()
    rules={'delete_list':'list.txt','delete_list_allow_undated':True}
    (root/'list.txt').write_text('first.jpg\t5\n')
    run([a,b],rules)[1].assert_not_called()
    queued,=conflicts.records(db,'primary',task)
    assert conflicts.select_action(db,'primary',task,queued['id'],queued['run'],'retry')
    run([a,b],rules,cloud_response=False)[1].assert_called_once()
    recovery,=conflicts.recovery_records(db)
    assert recovery['run']=='2' and recovery['rule']=='按清单删除'
    assert recovery['asset']=='A0' and recovery['version']=='r1'
    assert (root/'first.JPG').read_bytes()==b'photo'
    assert db.execute('SELECT state FROM cleanup_request').fetchone()==('pending',)
    run([a,b],rules)[1].assert_not_called()
    assert conflicts.recovery_records(db)==[recovery]
    assert conflicts.acknowledge_recovery(db,recovery['id'],recovery['run'])
    run([a,b],rules)[1].assert_not_called()
    assert (root/'first.JPG').read_bytes()==b'photo'


@pytest.mark.parametrize('remove,outcome',[(True,'local_deleted'), (False,'isolated')])
def test_completed_local_tickets_record_real_outcome(backup,remove,outcome):
    _,root,db,task=backup
    root=root.resolve()
    inv=SimpleNamespace(db=db,run='r2',scope=scope_for(task),zone={'name':'z'},volume=[1,2,3],
                        settings=conflicts.task_settings(task),roots=[root],guard=lambda:None)
    worker=Cleanup(inv,{})
    path=root/'cleanup.JPG'
    path.write_bytes(b'temporary')
    rule='同步删除本地文件' if remove else '隔离未认领文件'
    worker.ticket(rule,None,None,path,require_choice=True,evidence=stamp(path))
    ticket,=conflicts.records(db,'primary',task)
    proof=stamp(path)
    db.execute("UPDATE backup_conflict SET last_run='r1',decision=?,approval_stamp=? WHERE id=?",
               ('allow_delete' if remove else 'retry',json.dumps(proof) if remove else None,ticket['id']))
    worker.move_group(ticket['id'],[(path,proof)],remove=remove,approval=json.dumps(proof) if remove else None)
    assert not path.exists()
    done,=history(db,task)
    assert done['cleanup_outcome']==outcome and done['run']=='r2'


def test_existing_successful_cloud_request_does_not_claim_a_new_execution(backup):
    run,root,db,task=backup
    a,b=assets()
    rules={'delete_list':'list.txt','delete_list_allow_undated':True}
    path=root/'list.txt'
    path.write_text('first.jpg\t5\n')
    run([a,b],rules)[1].assert_not_called()
    first,=conflicts.records(db,'primary',task)
    assert conflicts.select_action(db,'primary',task,first['id'],first['run'],'retry')
    run([a,b],rules)[1].assert_called_once()
    path.write_text('# new list revision\nfirst.jpg\t5\n')
    run([a,b],rules)[1].assert_not_called()
    queued,=conflicts.records(db,'primary',task)
    assert conflicts.select_action(db,'primary',task,queued['id'],queued['run'],'retry')
    run([a,b],rules)[1].assert_not_called()
    duplicate=next(r for r in history(db,task) if r['id']==queued['id'])
    assert duplicate['decision']=='changed' and duplicate['run']==queued['run']
    assert '本轮未发送请求' in duplicate['detail']

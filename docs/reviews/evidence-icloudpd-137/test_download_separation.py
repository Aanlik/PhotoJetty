"""Offline merged-candidate experiment; run with upstream v1.37.0 tests on PYTHONPATH."""
from contextlib import ExitStack
import logging
from unittest.mock import MagicMock, patch
import pytest
from app.config import Task
from app.engine import command
from app.cli_policy import DESTRUCTIVE_USER_OPTIONS, validate_argv
from icloudpd.base import _process_all_users_once
from icloudpd.cli import parse
from icloudpd.status import StatusExchange
from tests.test_xmp_conflicts import distinct_masters, media_writer
from tests.test_autodelete_integration import library

cases = [
    dict(auto_delete=True),
    dict(prune_orphans=True, prune_orphans_adopt_existing=True),
    dict(delete_after_download=True),
    dict(keep_icloud_recent_days=1),
    dict(delete_list='delete.txt', delete_list_allow_undated=True, delete_list_max=2),
]

def run(argv, photos, root):
    glob, users = parse(argv[4:])
    current = library(*photos)
    current.library_type = 'shared'
    client = MagicMock()
    client.photos.private_libraries = {users[0].library: current}
    with patch('icloudpd.base.authenticator',return_value=client):
        return _process_all_users_once(glob,users,logging.getLogger(__name__),StatusExchange())

@pytest.mark.parametrize('options', cases)
def test_download_only_across_two_runs(tmp_path,monkeypatch,media_writer,options):
    monkeypatch.chdir(tmp_path)
    settings = dict(folder_structure='none',library='SharedSync-test', **options)
    raw = dict(email='test@example.invalid',region='com',folder='Photos',videos=True)
    original = Task.parse(dict(raw,advanced=settings))
    unsafe = command(original,'backup',tmp_path/'session')
    assert set(unsafe) & DESTRUCTIVE_USER_OPTIONS
    with pytest.raises(ValueError):
        validate_argv('backup', unsafe, allow_destructive=False)
    # Experiment only: explicitly select a download-only copy, keep the saved job intact.
    only = Task.parse(dict(raw,advanced={k:v for k,v in settings.items() if k not in options}))
    argv = command(only,'backup',tmp_path/'session')
    assert validate_argv('backup',argv,allow_destructive=False)==argv
    assert set(argv).isdisjoint(DESTRUCTIVE_USER_OPTIONS)
    assert only.folder==original.folder and only.advanced.library==original.advanced.library
    old,new=distinct_masters()
    new._master_record['fields']['filenameEnc']={'type':'STRING','value': 'new.jpg'}
    # Do not mutate fixture fields shared by both asset objects.
    old._master_record['fields']=dict(old._master_record['fields'],filenameEnc={'type':'STRING','value':'test.jpg'})
    (tmp_path/'test.JPG').write_bytes(b'old')
    (tmp_path/'test-5.JPG').write_bytes(b'!')
    (tmp_path/'keep-local.JPG').write_bytes(b'user original')
    paths=['icloudpd.base.delete_photo','icloudpd.base.delete_from_list',
           'icloudpd.base.autodelete_photos','icloudpd.autodelete.delete_file',
           'icloudpd.base.PruneSnapshot']
    with ExitStack() as stack:
        hooks=[stack.enter_context(patch(p,side_effect=AssertionError(p))) for p in paths]
        assert run(argv,[old],tmp_path)==0
        assert run(argv,[old,new],tmp_path)==0
        for hook in hooks: hook.assert_not_called()
    assert (tmp_path/'new.JPG').read_bytes()==b'photo' and media_writer.call_count==1
    assert (tmp_path/'test-5.JPG').read_bytes()==b'!' and (tmp_path/'test.JPG').read_bytes()==b'old'
    assert (tmp_path/'keep-local.JPG').read_bytes()==b'user original'
    assert original.advanced.has_destructive()

def test_current_mixed_job_positive_control(tmp_path,monkeypatch,media_writer):
    monkeypatch.chdir(tmp_path)
    raw=dict(email='test@example.invalid',region='com',folder='Photos',videos=True,
             advanced=dict(folder_structure='none',keep_icloud_recent_days=1))
    argv=command(Task.parse(raw),'backup',tmp_path/'session')
    (tmp_path/'test.JPG').write_bytes(b'old')
    (tmp_path/'test-5.JPG').write_bytes(b'!')
    with patch('icloudpd.base.delete_photo',return_value=True) as delete:
        assert run(argv,distinct_masters()[:1],tmp_path)==0
        delete.assert_called_once()
        media_writer.assert_not_called()

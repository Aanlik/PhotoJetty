import json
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

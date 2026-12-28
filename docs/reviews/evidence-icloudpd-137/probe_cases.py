import json
from unittest import mock
from tests.test_xmp_conflicts import sync, distinct_masters, shared, media_writer
from icloudpd.autodelete_manifest import AutoDeleteManifest

def test_shared_media(tmp_path,media_writer):
    a,b=distinct_masters()
    assert sync(tmp_path,[a,b],"--folder-structure","none","--auto-delete")==0
    state=json.loads((tmp_path/AutoDeleteManifest.filename).read_text())
    print("SHARED MEDIA",a.id,b.id,{k:list(v) for k,v in state['files'].items()})
    assert len([k for k,v in state['files'].items() if any(p.lower().endswith('.jpg') for p in v)])==1

def test_suffix(tmp_path,media_writer):
    (tmp_path/'test.JPG').write_bytes(b'old')
    (tmp_path/'test-5.JPG').write_bytes(b'!')
    with mock.patch('icloudpd.base.delete_photo',return_value=True) as remove:
        rc=sync(tmp_path,shared((0,)),'--folder-structure','none','--keep-icloud-recent-days','1')
    print("SUFFIX",rc,remove.call_count,media_writer.call_count)
    assert remove.call_count==1 and media_writer.call_count==0

def test_xmp_report(tmp_path,monkeypatch,media_writer):
    summary=tmp_path/'summary.json'
    monkeypatch.setenv('PHOTOJETTY_SUMMARY_PATH',str(summary))
    (tmp_path/'test.JPG').write_bytes(b'photo')
    with mock.patch('icloudpd.xmp_sidecar.generate_xml',side_effect=OSError('fixture')) as fail:
        rc=sync(tmp_path,shared((0,)),'--folder-structure','none','--xmp-sidecar-only')
    print("XMP",rc,fail.call_count,summary.read_text())
    assert fail.called and not list(tmp_path.glob('*.xmp'))

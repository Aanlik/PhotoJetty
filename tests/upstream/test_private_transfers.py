"""Use the original HTTP fixtures, but only resume bytes from this invocation."""
import errno
import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest
from tests import test_partial_download as upstream
from tests.test_xmp_conflicts import media_writer, shared, sync


@pytest.fixture
def transfer(tmp_path):
    case = upstream.PartialDownloadTestCase()
    with patch('tempfile.mkdtemp', return_value=str(tmp_path)):
        case.setUp()
    return case


@pytest.mark.parametrize('size', [40, 100, 110])
def test_preview_and_download_ignore_old_offsets(transfer, size):
    path = Path(transfer.download_path)
    old = Path(str(path) + '.part')
    old.write_bytes(b'x' * size)
    for preview in (True, False):
        assert transfer.download([upstream.partial_response(0, 100)], dry_run=preview)
        assert old.read_bytes() == b'x' * size
        assert path.exists() != preview
    assert path.read_bytes() == upstream.CONTENT
    assert transfer.starts() == [0, 0]


@pytest.mark.parametrize('header', [None, 'bytes 20-99/100', 'bytes 40-99/*'])
def test_bad_range_never_publishes(transfer, header):
    response = upstream.partial_response(40, 100)
    response.status_code = 206
    if header is None:
        del response.headers['Content-Range']
    else:
        response.headers['Content-Range'] = header
    assert not transfer.download([upstream.partial_response(0, 40), response])
    assert transfer.starts() == [0, 40]
    assert not Path(transfer.download_path).exists()
    assert response.raw.closed


@pytest.mark.parametrize('header', [True, False])
def test_full_response_replaces_private_prefix(transfer, header):
    assert transfer.download([upstream.partial_response(0, 40), transfer.whole_file_response(header)])
    assert transfer.starts() == [0, 40]
    assert Path(transfer.download_path).read_bytes() == upstream.CONTENT


def test_repeated_ignored_range_is_bounded(transfer):
    assert not transfer.download([upstream.dropped_response(0, n) for n in (40, 60, 80)])
    assert transfer.starts() == [0, 40, 60]
    assert not Path(transfer.download_path).exists()


def pair():
    a, b = shared((0,))[0], shared((1,))[0]
    b._master_record['fields']['filenameEnc']['value'] = 'other.jpg'
    return a, b


def test_locked_bad_file_does_not_abort_next_asset(tmp_path, monkeypatch, media_writer, caplog):
    summary = tmp_path/'summary'
    monkeypatch.setenv('PHOTOJETTY_SUMMARY_PATH', str(summary))
    a, b = pair()
    a._master_record['fields']['resOriginalRes']['value']['size'] = 6
    unlink = os.unlink
    denied = set()

    def refuse_bad_file(path):
        denied.add(os.stat(path).st_ino)
        raise PermissionError('locked')

    def locked(path, *args, **kwargs):
        if os.stat(path, dir_fd=kwargs.get('dir_fd')).st_ino in denied:
            raise PermissionError('locked')
        return unlink(path, *args, **kwargs)

    with patch('os.remove', refuse_bad_file), patch('os.unlink', locked), \
            patch('icloudpd.base.delete_photo') as delete:
        assert sync(tmp_path, [a, b], '--folder-structure', 'none', '--delete-after-download') == 0
    delete.assert_not_called()
    assert not (tmp_path/'test.JPG').exists()
    assert (tmp_path/'other.JPG').read_bytes() == b'photo'
    result = json.loads(summary.read_text())
    assert result['listing_complete'] and not result['inventory_complete']
    assert result['assets_downloaded'] == result['assets_failed'] == 1
    assert result['cleanup_notice'] and '临时目录清理失败' in caplog.text


@pytest.mark.parametrize('code', [errno.EROFS, errno.ENOSPC, errno.EIO])
def test_storage_failure_stops_and_saves_progress(tmp_path, monkeypatch, media_writer, code):
    summary = tmp_path/'summary'
    monkeypatch.setenv('PHOTOJETTY_SUMMARY_PATH', str(summary))
    from icloudpd import download
    write = download.download_response_to_path
    def fail_second(*args):
        if media_writer.call_count == 2:
            raise OSError(code, 'storage')
        return write(*args)
    a, b = pair()
    c = shared((2,))[0]
    c._master_record['fields']['filenameEnc']['value'] = 'last.jpg'
    with patch.object(download, 'download_response_to_path', fail_second):
        assert sync(tmp_path, [a, b, c], '--folder-structure', 'none') == 1
    result = json.loads(summary.read_text())
    assert media_writer.call_count == 2
    assert not result['listing_complete'] and not result['inventory_complete']
    assert result['assets_downloaded'] == result['assets_failed'] == 1
    assert (tmp_path/'test.JPG').read_bytes() == b'photo'
    assert not (tmp_path/'other.JPG').exists()


def test_stream_error_in_asset_uses_network_retry(tmp_path, monkeypatch, media_writer):
    from requests.exceptions import ChunkedEncodingError
    from icloudpd import download
    summary = tmp_path/'summary'
    monkeypatch.setenv('PHOTOJETTY_SUMMARY_PATH', str(summary))
    actual = download.download_media
    attempts = []

    def interrupted(*args, **kwargs):
        attempts.append(1)
        if len(attempts) == 1:
            raise ChunkedEncodingError('interrupted')
        return actual(*args, **kwargs)

    reader, writer = os.pipe()
    try:
        monkeypatch.setenv('PHOTOJETTY_RETRY_FD', str(writer))
        with patch.object(download, 'download_media', interrupted), patch('icloudpd.base.time.sleep') as delay:
            assert sync(tmp_path, shared((0,)), '--folder-structure', 'none') == 0
            delay.assert_called_once_with(5)
    finally:
        os.close(reader)
        os.close(writer)
    result = json.loads(summary.read_text())
    assert result['listing_complete'] and result['assets_downloaded'] == 1
    assert result['assets_failed'] == 0

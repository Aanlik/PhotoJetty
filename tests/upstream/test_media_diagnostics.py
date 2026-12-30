import logging
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from requests import Response, Session

from icloudpd.download import _request_media
from pyicloud_ipd.exceptions import PyiCloudAPIResponseException
from pyicloud_ipd.session import PyiCloudSession
from pyicloud_ipd.version_size import AssetVersionSize, LivePhotoVersionSize


@pytest.mark.parametrize('status, content_type, content, expected_status', [
    (410, 'text/plain', b'Gone', 410),
    (410, 'application/json', b'{"errorMessage":"Gone","errorCode":410}', 410),
    (200, 'application/json', b'{"errorMessage":"Service error","errorCode":410}', None),
])
def test_download_report_separates_http_response_and_service_code(
        tmp_path, monkeypatch, caplog, status, content_type, content, expected_status):
    service = SimpleNamespace(password_filter=None, http_timeout=None, session_data={},
                              session_path=tmp_path / 'session.json', cookiejar_path='fixture', requires_2sa=False)
    session = PyiCloudSession(service)
    monkeypatch.setattr(session, 'cookies', Mock())
    response = Response()
    response.status_code = status
    response.reason = 'Gone'
    response.headers = {'Content-Type': content_type}
    response._content = content
    monkeypatch.setattr(Session, 'request', Mock(return_value=response))
    engine = SimpleNamespace(photos=SimpleNamespace(session=session))
    photo = SimpleNamespace(download=lambda sess, url, offset: sess.get(url))
    logger = logging.getLogger('test-media-report')
    version = SimpleNamespace(url='https://icloud.invalid/private?secret=do-not-log')

    with pytest.raises(PyiCloudAPIResponseException) as raised:
        _request_media(logger, engine, photo, '/media/private/IMG_1234.HEIC', version, AssetVersionSize.ORIGINAL, 0)
    assert raised.value.http_status == expected_status
    events = [record.getMessage() for record in caplog.records if record.name == logger.name]
    if expected_status is None:
        assert events == []
    else:
        assert events == ['Media download response: HTTP 410; component=asset-original; file=IMG_1234.HEIC']


def test_download_report_for_raw_non_ok_response_keeps_component_and_response(caplog):
    logger = logging.getLogger('test-media-report')
    response = SimpleNamespace(status_code=410)
    photo = SimpleNamespace(download=Mock(return_value=response))
    engine = SimpleNamespace(photos=SimpleNamespace(session=object()))
    version = SimpleNamespace(url='https://icloud.invalid/private?secret=not-a-log-field')

    assert _request_media(logger, engine, photo, '/media/IMG_1234.MOV', version, LivePhotoVersionSize.ORIGINAL, 2) is response
    photo.download.assert_called_once_with(engine.photos.session, version.url, 2)
    assert [record.getMessage() for record in caplog.records] == [
        'Media download response: HTTP 410; component=live-original; file=IMG_1234.MOV',
    ]

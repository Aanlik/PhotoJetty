"""PhotoJetty contracts exercised with the upstream 1.37.1 fixture suite."""
import base64
import json
import logging
import os
from pathlib import Path
from unittest import mock

import pytest
from requests import Response
from requests.exceptions import ChunkedEncodingError

from icloudpd.base import _process_all_users_once
from icloudpd.cli import parse
from icloudpd.status import StatusExchange
from pyicloud_ipd.exceptions import PyiCloudAPIResponseException
from pyicloud_ipd.session import PyiCloudSession
from tests.test_autodelete_integration import library
from tests.test_shared_master_assets import FakeAlbum, FakeResponse, make_library
from tests.test_xmp_conflicts import media_writer, shared, sync


def test_returned_asset_without_master_is_a_failed_listing(tmp_path, monkeypatch):
    summary = tmp_path / "summary.json"
    monkeypatch.setenv("PHOTOJETTY_SUMMARY_PATH", str(summary))

    class NoMasterPage(FakeAlbum):
        def __len__(self):
            return len(self.assets)

        def photos_request(self):
            return FakeResponse({"records": self.assets[self.offset:]})

    current = library()
    current.all = NoMasterPage(make_library(1, {}), 10)
    with mock.patch("icloudpd.base.autodelete_photos") as cleanup:
        assert sync(tmp_path, [], "--auto-delete", current=current) == 1
        cleanup.assert_not_called()
    result = json.loads(summary.read_text())
    assert not result["listing_complete"]
    assert result["assets_scanned"] == result["assets_failed"] == 1


def test_sign_in_interruption_never_consumes_download_retries(tmp_path, monkeypatch):
    config, users = parse(["--username", "test@example.invalid", "--directory", str(tmp_path),
                           "--password-provider", "console", "--mfa-provider", "console"])
    summary = tmp_path / "summary.json"
    monkeypatch.setenv("PHOTOJETTY_SUMMARY_PATH", str(summary))
    login = mock.Mock(side_effect=ChunkedEncodingError("interrupted sign-in"))
    monkeypatch.setattr("icloudpd.base.authenticator", login)
    read, write = os.pipe()
    try:
        monkeypatch.setenv("PHOTOJETTY_RETRY_FD", str(write))
        with mock.patch("icloudpd.base.time.sleep") as delay:
            assert _process_all_users_once(config, users, logging.getLogger(__name__),
                                           StatusExchange()) == 1
        login.assert_called_once()
        delay.assert_not_called()
    finally:
        os.close(write)
        os.close(read)
    result = json.loads(summary.read_text())
    assert not result["listing_complete"]
    assert result["assets_scanned"] == 0


def test_retry_keeps_run_wide_download_counts(tmp_path, monkeypatch, media_writer):
    summary = tmp_path / "summary.json"
    monkeypatch.setenv("PHOTOJETTY_SUMMARY_PATH", str(summary))
    items = shared((0,))
    def first_page():
        yield items[0]
        raise ChunkedEncodingError("interrupted page")
    current = library(*items)
    current.all.__iter__.side_effect = [first_page(), iter(items)]
    read, write = os.pipe()
    try:
        monkeypatch.setenv("PHOTOJETTY_RETRY_FD", str(write))
        with mock.patch("icloudpd.base.time.sleep") as delay:
            assert sync(tmp_path, items, current=current) == 0
        delay.assert_called_once_with(5)
    finally:
        os.close(read)
        os.close(write)
    result = json.loads(summary.read_text())
    assert result["assets_scanned"] == result["assets_downloaded"] == result["files_downloaded"] == 1
    assert result["assets_existing"] == result["assets_failed"] == 0
    assert media_writer.call_count == 1


@pytest.mark.parametrize("details,expected_code", [({}, "Unknown"), ({"service_errors": []}, "Unknown"),
                         ({"service_errors": [{}], "errorCode": "BAD_RESPONSE"}, "BAD_RESPONSE")])
def test_session_without_error_details_preserves_api_error(tmp_path, details, expected_code):
    service = mock.MagicMock()
    service.session_path = tmp_path / "session"
    service.session_data = {}
    service.password_filter = None
    session = PyiCloudSession(service)
    session.cookies.save = mock.Mock()
    response = Response()
    response.status_code = 200
    response.headers["Content-Type"] = "application/json"
    response._content = json.dumps({"hasError": True, **details}).encode()
    with mock.patch("requests.Session.request", return_value=response):
        with pytest.raises(PyiCloudAPIResponseException) as error:
            session.get("https://example.invalid")
    assert error.value.code == expected_code
    assert error.value.reason == "Unknown reason"


@pytest.mark.parametrize("size",[2, 5, 7])
def test_untrusted_prior_partial_is_not_promoted_reused_or_removed(tmp_path, media_writer, size):
    partial = tmp_path / (base64.b32encode(b"abcd").decode() + ".part")
    partial.write_bytes(b"x" * size)
    assert sync(tmp_path, shared((0,)), "--folder-structure", "none") == 0
    assert partial.read_bytes() == b"x" * size
    assert (tmp_path/"test.JPG").read_bytes() == b"photo"
    assert media_writer.call_args.args[-1] == 0


def test_standalone_does_not_adopt_existing_media(tmp_path, media_writer):
    local = tmp_path / "test.JPG"
    local.write_bytes(b"local")
    assert sync(tmp_path, shared((0,)), "--folder-structure", "none", "--auto-delete") == 0
    manifest = json.loads((tmp_path / ".icloudpd-autodelete.json").read_text())
    assert not any("test.JPG" in paths for paths in manifest["files"].values())
    assert local.read_bytes() == b"local"


def test_missing_metadata_is_not_dumped(tmp_path, monkeypatch, media_writer, caplog):
    monkeypatch.chdir(tmp_path)
    (item,) = shared((0,))
    del item._master_record["fields"]["resOriginalRes"]["value"]["downloadURL"]
    assert sync(tmp_path, [item], "--only-print-filenames") == 0
    assert "missing metadata field" in caplog.text
    assert not Path("icloudpd-photo-error.json").exists()


def test_unknown_cloud_delete_is_not_replayed_without_xmp(tmp_path, media_writer):
    with mock.patch("icloudpd.base.delete_photo", side_effect=ChunkedEncodingError("lost response")) as remove:
        assert sync(tmp_path, shared((0,)), "--delete-after-download") == 1
    remove.assert_called_once()


def test_broken_standalone_stream_is_bounded(tmp_path, media_writer):
    items = shared((0,))
    current = library(*items)
    def fail():
        raise ChunkedEncodingError("listing interrupted")
        yield  # make a generator
    current.all.__iter__.side_effect = fail
    assert sync(tmp_path, items, current=current) == 1
    assert current.all.__iter__.call_count == 3


@pytest.mark.parametrize("flags,complete", [((), False), (("--recent", "1"), True),
                                           (("--recent", "2"), False)])
def test_managed_short_listing_never_certifies_missing_items(tmp_path, monkeypatch, media_writer,
                                                            flags, complete):
    summary = tmp_path / "summary.json"
    monkeypatch.setenv("PHOTOJETTY_SUMMARY_PATH", str(summary))
    items = shared((0,))
    current = library(*items)
    current.all.__len__.return_value = 3
    with mock.patch("icloudpd.base._listing_ended_early", return_value=False):
        assert sync(tmp_path, items, *flags, current=current) == (0 if complete else 1)
    result = json.loads(summary.read_text())
    assert result["listing_complete"] is complete
    assert result["assets_scanned"] == result["assets_downloaded"] == 1


def test_successful_xmp_only_does_not_count_a_missing_download(tmp_path, monkeypatch, media_writer):
    summary = tmp_path / "summary.json"
    monkeypatch.setenv("PHOTOJETTY_SUMMARY_PATH", str(summary))
    local = tmp_path / "test.JPG"
    local.write_bytes(b"photo")
    assert sync(tmp_path, shared((0,)), "--folder-structure", "none", "--xmp-sidecar-only") == 0
    assert (tmp_path / "test.JPG.xmp").exists()
    assert json.loads(summary.read_text())["assets_failed"] == 0
    media_writer.assert_not_called()


def test_duplicate_record_cannot_fill_in_for_an_absent_record(tmp_path, monkeypatch, media_writer):
    summary = tmp_path / "summary.json"
    monkeypatch.setenv("PHOTOJETTY_SUMMARY_PATH", str(summary))
    (item,) = shared((0,))
    assert sync(tmp_path, [item, item]) == 1
    result = json.loads(summary.read_text())
    assert not result["listing_complete"] and result["assets_scanned"] == 1

"""Opt-in PhotoJetty session check. No password fallback or interactive login."""

import argparse
import json
import logging
import os
import shutil
import stat
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from requests import ConnectionError, Response, Timeout

from pyicloud_ipd.base import PyiCloudService
from pyicloud_ipd.exceptions import (
    PyiCloud2SARequiredException,
    PyiCloudAPIResponseException,
    PyiCloudConnectionErrorException,
    PyiCloudServiceUnavailableException,
)


class Outcome(Exception):
    def __init__(self, result: str):
        self.result = result


def check_response(response: Response, **kwargs: Any) -> None:
    status = response.status_code
    if status == 429:
        raise Outcome("limited")
    if 500 <= status < 600:
        raise Outcome("service")
    if status != 200:
        raise Outcome("unknown")


class Check(PyiCloudService):
    """Use upstream cookie loading and validation, never its password retry."""

    def authenticate(self, force_refresh: bool = False) -> None:
        if not self.session_data.get("session_token"):
            raise Outcome("unknown")
        self.session.hooks["response"].append(check_response)
        try:
            self.data = self._validate_token()
        finally:
            if check_response in self.session.hooks["response"]:
                self.session.hooks["response"].remove(check_response)
        if self.requires_2fa or self.requires_2sa:
            raise Outcome("challenge")
        if not self.data.get("dsInfo", {}).get("dsid") or not self.data.get("webservices"):
            raise Outcome("unknown")
        self.params.update({"dsid": self.data["dsInfo"]["dsid"]})
        self._webservices = self.data["webservices"]


def validate(
    domain: str,
    account: str,
    source: Path,
    service: type[Check],
    albums: list[dict[str, str | None]] | None = None,
) -> str:
    # The upstream request writes cookies even for some rejected responses.
    with TemporaryDirectory() as tmp:
        files = list(source.iterdir())
        if not files:
            return "missing"
        for path in files:
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                return "unknown"
            shutil.copyfile(path, Path(tmp) / path.name)
        client = service(domain, account, lambda: None, cookie_directory=tmp)
        try:
            if albums is not None:
                from icloudpd.photojetty_albums import catalog

                library = client.photos
                library.ensure_indexing_checked()
                albums.extend(catalog(library))
        finally:
            client.session.close()
        return "valid"


def check(
    domain: str,
    account: str,
    source: Path,
    service: type[Check] = Check,
    *,
    primary_albums: bool = False,
) -> dict[str, object]:
    albums: list[dict[str, str | None]] = []
    try:
        result = validate(domain, account, source, service, albums if primary_albums else None)
    except Outcome as outcome:
        result = outcome.result
    except KeyboardInterrupt:
        result = "cancelled"
    except (PyiCloudConnectionErrorException, Timeout, ConnectionError, TimeoutError):
        result = "network"
    except PyiCloudServiceUnavailableException:
        result = "service"
    except PyiCloud2SARequiredException:
        result = "challenge"
    except PyiCloudAPIResponseException as error:
        result = "limited" if error.code in ("ACCESS_DENIED", "429") else "unknown"
    except Exception:
        result = "unknown"
    if primary_albums:
        return {
            "version": 1,
            "stage": "primary_albums",
            "result": result,
            "albums": albums if result == "valid" else [],
        }
    return {
        "version": 1,
        "stage": "session",
        "result": result,
        "retryable": result in ("network", "service", "limited"),
    }


def main() -> int:
    logging.disable(logging.CRITICAL)
    os.umask(0o077)
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--domain", choices=["com", "cn"], required=True)
    parser.add_argument("--cookie-directory", type=Path, required=True)
    parser.add_argument("--primary-albums", action="store_true")
    args = parser.parse_args()
    account = sys.stdin.readline().strip()
    if not account or not args.cookie_directory.is_dir() or args.cookie_directory.is_symlink():
        return 2
    print(
        json.dumps(
            check(args.domain, account, args.cookie_directory, primary_albums=args.primary_albums)
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""PhotoJetty's optional primary-library album inventory and discovery CLI."""

import argparse
import json
import logging
import os
import shutil
import stat
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Sequence

from requests import ConnectionError, Timeout

from pyicloud_ipd.exceptions import (
    PyiCloud2SARequiredException,
    PyiCloudAPIResponseException,
    PyiCloudConnectionErrorException,
    PyiCloudServiceUnavailableException,
)
from pyicloud_ipd.services.photos import PhotoAlbum, PhotoLibrary


class Inventory(PhotoLibrary):
    strict_album_listing = True
    paths: list[str]

    def _fetch_folders(self) -> Sequence[tuple[str, dict[str, Any]]]:
        records = super()._fetch_folders()
        self.paths = [path for path, _ in records]
        return records


def _inventory(library: PhotoLibrary) -> tuple[list[dict[str, str | None]], dict[str, PhotoAlbum]]:
    if library.endpoint_type == "shared":
        raise ValueError("Album listing unavailable")
    view = Inventory(
        library.service_endpoint,
        library.params,
        library.session,
        library.zone_id,
        library.library_type,
        check_indexing_state=False,
    )
    # Collect pre-merge paths and verify the actual CLI lookup on the very same pages.
    lookup = view.albums
    names = [*view.SMART_FOLDERS, *view.paths]
    counts = Counter(names)
    rows = []
    for index, name in enumerate(names):
        system = index < len(view.SMART_FOLDERS)
        selectable = (
            not system
            and counts[name] == 1
            and bool(name.strip())
            and name.isprintable()
            and str(lookup[name]) == name
        )
        rows.append(
            {
                "name": name,
                "kind": "system" if system else "user",
                "key": name if selectable else None,
            }
        )
    return rows, lookup


def catalog(library: PhotoLibrary) -> list[dict[str, str | None]]:
    return _inventory(library)[0]


def sole_user_album(library: PhotoLibrary) -> PhotoAlbum:
    rows, lookup = _inventory(library)
    keys = [row["key"] for row in rows if row["kind"] == "user"]
    if len(keys) != 1 or keys[0] is None:
        raise ValueError("Expected one unambiguous user album")
    return lookup[keys[0]]


def discover(
    domain: str,
    account: str,
    source: Path,
    service: type[Any] | None = None,
) -> dict[str, object]:
    """Discover libraries and primary-library albums without interactive prompts."""
    from icloudpd.photojetty_session import Check, Outcome

    client_cls = Check if service is None else service
    try:
        if not source.is_dir() or source.is_symlink():
            return {"version": 1, "status": "needs_auth", "libraries": [], "albums": []}
        with TemporaryDirectory() as tmp:
            files = list(source.iterdir())
            if not files:
                return {"version": 1, "status": "needs_auth", "libraries": [], "albums": []}
            for path in files:
                info = path.lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                    return {"version": 1, "status": "unknown", "libraries": [], "albums": []}
                shutil.copyfile(path, Path(tmp) / path.name)
            client = client_cls(domain, account, lambda: None, cookie_directory=tmp)
            try:
                photos_service = client.photos
                # Same vendored enumeration as the engine, with count-only diagnostics.
                diagnostics: dict[str, dict] = {"private": {}, "shared": {}}
                private = photos_service._fetch_libraries("private", diagnostics["private"])
                shared = photos_service._fetch_libraries("shared", diagnostics["shared"])
                library_names = sorted(private.keys() | shared.keys())
                photos_service.ensure_indexing_checked()
                albums = catalog(photos_service)
            finally:
                client.session.close()
        return {
            "version": 1,
            "status": "ok",
            "libraries": library_names,
            "diagnostics": diagnostics,
            "albums": albums,
        }
    except Outcome as outcome:
        status = "needs_auth" if outcome.result in ("challenge", "missing") else outcome.result
        return {"version": 1, "status": status, "libraries": [], "albums": []}
    except (PyiCloud2SARequiredException,):
        return {"version": 1, "status": "needs_auth", "libraries": [], "albums": []}
    except (PyiCloudConnectionErrorException, Timeout, ConnectionError, TimeoutError):
        return {"version": 1, "status": "network", "libraries": [], "albums": []}
    except PyiCloudServiceUnavailableException:
        return {"version": 1, "status": "service", "libraries": [], "albums": []}
    except PyiCloudAPIResponseException as error:
        status = "limited" if error.code in ("ACCESS_DENIED", "429") else "unknown"
        return {"version": 1, "status": status, "libraries": [], "albums": []}
    except Exception:
        return {"version": 1, "status": "unknown", "libraries": [], "albums": []}


def main(argv: Sequence[str] | None = None) -> int:
    logging.disable(logging.CRITICAL)
    os.umask(0o077)
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--domain", choices=["com", "cn"], required=True)
    parser.add_argument("--cookie-directory", type=Path, required=True)
    args = parser.parse_args(argv)
    account = sys.stdin.readline().strip() if not sys.stdin.isatty() else ""
    payload = discover(args.domain, account or "photojetty", args.cookie_directory)
    print(json.dumps(payload, ensure_ascii=False))
    return 0 if payload.get("status") == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())

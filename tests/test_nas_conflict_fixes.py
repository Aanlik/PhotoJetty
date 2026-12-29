"""Unit tests for NAS PhotoJetty conflict fixes (inode reuse & recordChangeTag refresh)."""
import importlib.util
import json
import os
import sqlite3
import sys
import types
from pathlib import Path
from unittest.mock import patch

from app import backup_conflicts as conflicts
from icloudpd.photojetty_inventory import Inventory, encode, stamp


def _load_cleanup_module():
    """Load photojetty_cleanup without requiring srp in the test venv."""
    try:
        from icloudpd import photojetty_cleanup
        return photojetty_cleanup
    except ModuleNotFoundError as exc:
        if exc.name != "srp":
            raise
    fake_prune = types.ModuleType("icloudpd.prune")
    fake_prune.library_photo_ids = lambda *a, **kw: set()
    fake_prune.MEDIA_EXTENSIONS = {".jpg", ".jpeg", ".png", ".heic", ".mov"}
    fake_photos = types.ModuleType("pyicloud_ipd.services.photos")
    fake_photos.missing_master_ids = lambda *a, **kw: False
    fake_services = types.ModuleType("pyicloud_ipd.services")
    fake_services.photos = fake_photos
    fake_pyicloud = types.ModuleType("pyicloud_ipd")
    fake_pyicloud.services = fake_services

    module_path = Path(__file__).resolve().parents[1] / "engine" / "src" / "icloudpd" / "photojetty_cleanup.py"
    spec = importlib.util.spec_from_file_location("_test_photojetty_cleanup", module_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    with patch.dict(sys.modules, {
        "icloudpd.prune": fake_prune,
        "pyicloud_ipd": fake_pyicloud,
        "pyicloud_ipd.services": fake_services,
        "pyicloud_ipd.services.photos": fake_photos,
    }):
        spec.loader.exec_module(mod)
    return mod


def _make_task():
    return types.SimpleNamespace(
        identity="account",
        archive_root=None,
        advanced=None,
        folder="archive",
        model_dump=lambda **kwargs: {"folder": "archive"},
    )


def _open_inventory(tmp_path, root, run="run1", *, metadata_only=False):
    db_path = tmp_path / "state.db"
    db = sqlite3.connect(db_path, isolation_level=None)
    conflicts.init(db)
    task = _make_task()
    if not metadata_only:
        conflicts.begin_scan(db, "primary", task, run)
    spec = {
        "db": str(db_path),
        "run": run,
        "volume": [1, 2, 3],
        "guard_fd": -1,
        "roots": [str(root)],
    }
    if metadata_only:
        spec["metadata_scope"] = ["primary", "account", conflicts.destination(task)]
    inv = Inventory(spec, {"zoneName": "PrimarySync"})
    inv.guard = lambda: None
    return db, inv, task


def _res(asset="A1", version="v1", *, checksum="chk1", expected=5,
         master="M1", component="AssetVersionSize:original", media_type="public.jpeg"):
    return {
        "zone": {"zoneName": "PrimarySync"},
        "volume": [1, 2, 3],
        "asset": asset,
        "master": master,
        "version": version,
        "component": component,
        "resource": checksum,
        "media_type": media_type,
        "expected": expected,
    }


def test_referenced_elsewhere_ignores_deleted_inode_reuse(tmp_path):
    cleanup_mod = _load_cleanup_module()
    root = tmp_path / "archive"
    root.mkdir()
    db, inv, _ = _open_inventory(tmp_path, root)
    try:
        current = root / "IMG_0524.PNG"
        current.write_bytes(b"hello")
        proof = stamp(current)
        assert proof is not None

        # Simulate a stale DB row from a previously deleted file whose (dev, ino)
        # was later reused by IMG_0524.PNG.
        gone_path = root / "IMG_0522.PNG"
        stale_stamp = list(proof)
        stale_stamp[2] = 999
        stale_stamp[3] -= 10_000
        db.execute(
            "INSERT INTO inventory_reference VALUES(?,?,?,?,?,?,?,?)",
            (*inv.scope, encode(_res(asset="OLD", version="v0")), str(gone_path), encode(stale_stamp), 1, "old-run"),
        )
        # Also simulate a stale row at the exact same path with a different stamp.
        old_same_path_stamp = list(proof)
        old_same_path_stamp[1] += 12345
        db.execute(
            "INSERT INTO inventory_reference VALUES(?,?,?,?,?,?,?,?)",
            (*inv.scope, encode(_res(asset="OLD2", version="v0")), str(current), encode(old_same_path_stamp), 1, "old-run"),
        )
        # And a row pointing to another live file that has a different inode now.
        replaced = root / "IMG_0523.JPG"
        replaced.write_bytes(b"replaced")
        db.execute(
            "INSERT INTO inventory_reference VALUES(?,?,?,?,?,?,?,?)",
            (*inv.scope, encode(_res(asset="OLD3", version="v0")), str(replaced), encode(proof), 1, "old-run"),
        )

        cleanup = cleanup_mod.Cleanup(inv, {})
        assert cleanup.referenced_elsewhere("A1", current, proof) is False
    finally:
        inv.close()
        db.close()


def test_referenced_elsewhere_blocks_live_hardlink_and_same_path_stamp(tmp_path):
    cleanup_mod = _load_cleanup_module()
    root = tmp_path / "archive"
    root.mkdir()
    db, inv, _ = _open_inventory(tmp_path, root)
    try:
        current = root / "IMG_0524.PNG"
        current.write_bytes(b"hello")
        hardlink = root / "IMG_HARDLINK.PNG"
        os.link(current, hardlink)
        proof = stamp(current)
        assert proof is None  # st_nlink == 2 so stamp() returns None
        info = os.stat(current, follow_symlinks=False)
        raw_proof = [info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns]

        db.execute(
            "INSERT INTO inventory_reference VALUES(?,?,?,?,?,?,?,?)",
            (*inv.scope, encode(_res(asset="OTHER")), str(hardlink), encode(raw_proof), 1, "run0"),
        )
        cleanup = cleanup_mod.Cleanup(inv, {})
        assert cleanup.referenced_elsewhere("A1", current, raw_proof) is True

        # Remove hardlink; add a cross-task shared reference with exact same path and stamp.
        hardlink.unlink()
        db.execute("DELETE FROM inventory_reference")
        single_proof = stamp(current)
        assert single_proof is not None
        db.execute(
            "INSERT INTO inventory_reference VALUES(?,?,?,?,?,?,?,?)",
            ("other-task", "account", inv.destination, encode(_res(asset="A1")),
             str(current), encode(single_proof), 1, "run0"),
        )
        assert cleanup.referenced_elsewhere("A1", current, single_proof) is True
    finally:
        inv.close()
        db.close()


def test_move_batch_removes_only_deleted_component_references(tmp_path):
    cleanup_mod = _load_cleanup_module()
    root = tmp_path / "archive"
    root.mkdir()
    db, inv, _ = _open_inventory(tmp_path, root)
    try:
        media = root / "IMG_0524.PNG"
        sidecar = root / "IMG_0524.PNG.xmp"
        media.write_bytes(b"photo")
        sidecar.write_bytes(b"<xmp/>")
        media_proof = stamp(media)
        sidecar_proof = stamp(sidecar)
        assert media_proof and sidecar_proof

        inv.record(_res(asset="A1", component="AssetVersionSize:original"), str(media), media_proof, True)
        inv.record(_res(asset="A1", component="xmp:original"), str(sidecar), sidecar_proof, True)
        db.execute(
            "INSERT INTO inventory_mov_equivalence VALUES(?,?,?,?,?,?)",
            (*inv.scope, encode(_res(asset="A1", component="AssetVersionSize:original")), str(media), encode(media_proof)),
        )

        cleanup = cleanup_mod.Cleanup(inv, {"auto_delete": True})
        cleanup.move_batch([(media, media_proof)], remove=True)

        assert not media.exists()
        assert sidecar.exists()
        refs = db.execute("SELECT path FROM inventory_reference").fetchall()
        assert refs == [(str(sidecar),)]
        equiv = db.execute("SELECT path FROM inventory_mov_equivalence").fetchall()
        assert equiv == []
    finally:
        inv.close()
        db.close()


def test_trusted_and_candidate_accept_version_only_change_and_clear_conflict(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    media = root / "IMG_0492.JPG"
    media.write_bytes(b"photo")
    proof = stamp(media)
    assert proof is not None

    db, inv1, task = _open_inventory(tmp_path, root, run="run1")
    r_old = _res(asset="A492", version="3m60", checksum="chk-492", expected=5)
    inv1.record(r_old, str(media), proof, True)
    inv1.close()
    conflicts.finish_scan(db, "run1", "completed", True)

    # Seed a stale open unverified conflict matching the new version observation
    # (just like the existing NAS conflict rows for 3m64/3m65/3m66).
    r_new = _res(asset="A492", version="3m64", checksum="chk-492", expected=5)
    conflicts.begin_scan(db, "primary", task, "run2")
    inv2 = Inventory(
        {"db": str(tmp_path / "state.db"), "run": "run2", "volume": [1, 2, 3], "guard_fd": -1, "roots": [str(root)]},
        {"zoneName": "PrimarySync"},
    )
    inv2.guard = lambda: None
    obs = dict(
        **r_new,
        path=str(media),
        actual=proof[2],
        stamp=proof,
        reason="unverified",
        can_save=True,
        xmp="not_requested",
        settings=inv2.settings,
    )
    db.execute(
        "INSERT INTO backup_conflict(task,account,destination,observation,last_run,decision) VALUES(?,?,?,?,?,?)",
        (*inv2.scope, encode(obs), "run1", "open"),
    )

    try:
        assert inv2.trusted(r_new, str(media)) == (str(media), proof, True)
        selected, known, problem = inv2.candidate(r_new, str(media), True, lambda sink: False)
        assert (selected, known, problem) == (str(media), True, None)

        # Old version reference was cleaned; only new version remains.
        versions = [
            json.loads(raw)["version"]
            for (raw,) in db.execute("SELECT resource FROM inventory_reference WHERE path=?", (str(media),)).fetchall()
        ]
        assert versions == ["3m64"]

        # Existing open conflict for the same observation is resolved.
        decision, = db.execute("SELECT decision FROM backup_conflict WHERE observation=?", (encode(obs),)).fetchone()
        assert decision == "verified"
    finally:
        inv2.close()
        db.close()


def test_trusted_version_fallback_strict_rules(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    media = root / "IMG_0474.HEIC"
    media.write_bytes(b"photo")
    proof = stamp(media)
    assert proof is not None

    db, inv1, _ = _open_inventory(tmp_path, root, run="run1")
    inv1.record(_res(asset="A474", version="3m60", checksum="chk-474", expected=5), str(media), proof, True)
    inv1.close()
    conflicts.finish_scan(db, "run1", "completed", True)
    db.close()

    # metadata_only mode must still reject recordChangeTag changes.
    db_meta, inv_meta, _ = _open_inventory(tmp_path, root, run="meta", metadata_only=True)
    try:
        assert inv_meta.trusted(_res(asset="A474", version="3m65", checksum="chk-474", expected=5), str(media)) is None
    finally:
        inv_meta.close()
        db_meta.close()

    # Normal mode rejects checksum, expected-size, or local-stamp changes.
    db2, inv2, _ = _open_inventory(tmp_path, root, run="run2")
    try:
        assert inv2.trusted(_res(asset="A474", version="3m65", checksum="chk-DIFFERENT", expected=5), str(media)) is None
        assert inv2.trusted(_res(asset="A474", version="3m65", checksum="chk-474", expected=99), str(media)) is None

        media.write_bytes(b"alter")
        assert inv2.trusted(_res(asset="A474", version="3m65", checksum="chk-474", expected=5), str(media)) is None
    finally:
        inv2.close()
        db2.close()


def test_candidate_refreshes_mov_equivalence_on_version_change(tmp_path):
    root = tmp_path / "archive"
    root.mkdir()
    mov = root / "IMG_0474.MOV"
    mov.write_bytes(b"movie")
    proof = stamp(mov)
    assert proof is not None

    db, inv1, task = _open_inventory(tmp_path, root, run="run1")
    r_old = _res(
        asset="A474", version="3m60", checksum="chk-mov", expected=5,
        component="LivePhotoVersionSize:original", media_type="com.apple.quicktime-movie",
    )
    db.execute(
        "INSERT INTO inventory_mov_equivalence VALUES(?,?,?,?,?,?)",
        (*inv1.scope, encode(r_old), str(mov), encode(proof)),
    )
    inv1.close()
    conflicts.finish_scan(db, "run1", "completed", True)

    r_new = dict(r_old, version="3m65")
    conflicts.begin_scan(db, "primary", task, "run2")
    inv2 = Inventory(
        {"db": str(tmp_path / "state.db"), "run": "run2", "volume": [1, 2, 3], "guard_fd": -1, "roots": [str(root)]},
        {"zoneName": "PrimarySync"},
    )
    inv2.guard = lambda: None
    try:
        selected, known, problem = inv2.candidate(r_new, str(mov), True, lambda sink: False)
        assert (selected, known, problem) == (str(mov), True, None)
        equiv_versions = [
            json.loads(raw)["version"]
            for (raw,) in db.execute("SELECT resource FROM inventory_mov_equivalence WHERE path=?", (str(mov),)).fetchall()
        ]
        assert equiv_versions == ["3m65"]
        verified, = db.execute(
            "SELECT verified FROM inventory_reference WHERE path=? AND resource=?",
            (str(mov), encode(r_new)),
        ).fetchone()
        assert verified == 0
    finally:
        inv2.close()
        db.close()

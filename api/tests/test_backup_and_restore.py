"""Tests for SQLite online backup, full archive backup, restore, pruning, and scheduler."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tarfile
import time
from datetime import datetime
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.main import create_app
from app.services.backup import (
    BackupError,
    create_db_backup,
    create_full_backup,
    prune_backups,
    restore_backup,
    run_scheduled_maintenance_once,
    validate_backup,
)
from app.services.product_codes import BEIJING
from tests.conftest import TEST_PASSWORD, TEST_USERNAME


def _png_bytes(color: tuple[int, int, int] = (50, 120, 190)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (60, 60), color=color).save(buf, format="PNG")
    return buf.getvalue()


def _seed_sample_data(client: TestClient) -> tuple[int, str]:
    client.post("/api/auth/login", json={"username": TEST_USERNAME, "password": TEST_PASSWORD})
    wh = client.post("/api/warehouses", json={"name": "主仓"}).json()
    root = client.post("/api/categories", json={"name": "日用"}).json()
    child = client.post("/api/categories", json={"name": "杯具", "parent_id": root["id"]}).json()
    img = client.post(
        "/api/product-images",
        files={"file": ("cup.png", _png_bytes(), "image/png")},
    ).json()
    prod = client.post(
        "/api/products",
        json={
            "category_id": child["id"],
            "warehouse_id": wh["id"],
            "image_path": img["image_path"],
            "size": "10cm",
            "packagings": [{"packing_qty": 12}],
        },
    ).json()
    client.post(
        f"/api/products/{prod['id']}/stock/in",
        json={"product_packaging_id": prod["packagings"][0]["id"], "quantity": 9},
    )
    return prod["id"], img["image_path"]


def test_db_backup_validate_and_tamper_detection(settings_factory) -> None:
    settings = settings_factory()
    app = create_app(settings)
    with TestClient(app) as client:
        _seed_sample_data(client)
        res = create_db_backup(
            settings.backups_dir,
            database_url=settings.database_url,
            created_at=datetime(2026, 12, 4, 3, 30, 0, tzinfo=BEIJING),
        )
        assert res.kind == "db"
        assert res.backup_dir.name == "2026-12-04_033000"
        manifest = validate_backup(res.backup_dir)
        assert manifest["backup_version"] == 3
        assert manifest["kind"] == "db"

        # Tamper with backed-up DB bytes
        db_copy = res.backup_dir / "inventory.db"
        raw = bytearray(db_copy.read_bytes())
        raw[-1] ^= 0xFF
        db_copy.write_bytes(bytes(raw))
        with pytest.raises(BackupError):
            validate_backup(res.backup_dir)


def test_full_backup_and_restore_with_wal_cleanup(settings_factory) -> None:
    settings = settings_factory()
    app = create_app(settings)
    with TestClient(app) as client:
        prod_id, image_path = _seed_sample_data(client)
        full_res = create_full_backup(
            settings.backups_dir,
            database_url=settings.database_url,
            uploads_dir=settings.uploads_dir,
            created_at=datetime(2026, 12, 6, 4, 0, 0, tzinfo=BEIJING),
        )
        assert full_res.kind == "full"
        assert full_res.uploads_file_count == 1
        assert validate_backup(full_res.backup_dir)["uploads_file_count"] == 1

        # Mutate live DB and remove image after backup
        client.patch(f"/api/products/{prod_id}", json={"image_path": None, "size": "changed"})
        assert not (settings.uploads_dir / image_path).exists()

    # Engine is disposed after TestClient exits; verify force=False blocks overwrite
    with pytest.raises(BackupError):
        restore_backup(full_res.backup_dir, settings.data_dir, force=False)

    restored = restore_backup(full_res.backup_dir, settings.data_dir, force=True)
    assert restored.kind == "full"
    assert restored.database_integrity == "ok"
    assert restored.uploads_file_count == 1
    assert (settings.uploads_dir / image_path).is_file()
    assert full_res.backup_dir.is_dir()

    # Reboot app and confirm pre-mutation data and image are restored
    with TestClient(create_app(settings)) as client2:
        client2.post("/api/auth/login", json={"username": TEST_USERNAME, "password": TEST_PASSWORD})
        detail = client2.get(f"/api/products/{prod_id}").json()
        assert detail["size"] == "10cm"
        assert detail["image_path"] == image_path
        assert detail["total_carton_count"] == 9
        assert client2.get(f"/api/uploads/{image_path}").status_code == 200


def test_restore_rejects_unsafe_tar_members(tmp_path: Path) -> None:
    backup_dir = tmp_path / "bad_backup"
    backup_dir.mkdir()
    db_path = backup_dir / "inventory.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY)")
    conn.commit()
    conn.close()

    archive_path = backup_dir / "uploads.tar.gz"
    evil_payload = b"escape"
    with tarfile.open(archive_path, "w:gz") as tar:
        root_info = tarfile.TarInfo("uploads")
        root_info.type = tarfile.DIRTYPE
        tar.addfile(root_info)

        bad_info = tarfile.TarInfo("../escape.txt")
        bad_info.size = len(evil_payload)
        tar.addfile(bad_info, BytesIO(evil_payload))

    manifest = {
        "backup_version": 3,
        "kind": "full",
        "created_at": "2026-12-06T04:00:00+08:00",
        "database_filename": "inventory.db",
        "database_size": db_path.stat().st_size,
        "database_sha256": hashlib.sha256(db_path.read_bytes()).hexdigest(),
        "uploads_archive": "uploads.tar.gz",
        "uploads_file_count": 1,
        "uploads_archive_size": archive_path.stat().st_size,
        "uploads_sha256": hashlib.sha256(archive_path.read_bytes()).hexdigest(),
    }
    (backup_dir / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(BackupError, match="Unsafe path"):
        validate_backup(backup_dir)


def test_prune_backups_respects_retention_and_ignores_tmp(tmp_path: Path) -> None:
    backups_dir = tmp_path / "backups"
    (backups_dir / "db" / "2026-11-10_033000").mkdir(parents=True)  # 24 days old -> delete
    (backups_dir / "db" / "2026-11-25_033000").mkdir(parents=True)  # 9 days old -> keep
    (backups_dir / "db" / "2026-11-01_033000.tmp").mkdir(parents=True)  # .tmp -> ignore
    (backups_dir / "full" / "2026-09-20_040000").mkdir(parents=True)  # >8 weeks -> delete
    (backups_dir / "full" / "2026-11-29_040000").mkdir(parents=True)  # 5 days old -> keep

    now = datetime(2026, 12, 4, 12, 0, 0, tzinfo=BEIJING)
    deleted = prune_backups(backups_dir, db_retention_days=14, full_retention_weeks=8, now=now)
    assert deleted == {"db": 1, "full": 1}
    assert not (backups_dir / "db" / "2026-11-10_033000").exists()
    assert (backups_dir / "db" / "2026-11-25_033000").exists()
    assert (backups_dir / "db" / "2026-11-01_033000.tmp").exists()
    assert not (backups_dir / "full" / "2026-09-20_040000").exists()
    assert (backups_dir / "full" / "2026-11-29_040000").exists()


def test_scheduled_maintenance_once_is_idempotent(settings_factory) -> None:
    settings = settings_factory()
    app = create_app(settings)
    with TestClient(app) as client:
        _seed_sample_data(client)
        # Put one old orphan image and one fresh orphan image
        old_orphan = settings.product_images_dir / ("a" * 32 + ".webp")
        fresh_orphan = settings.product_images_dir / ("b" * 32 + ".webp")
        old_orphan.write_bytes(b"old")
        fresh_orphan.write_bytes(b"fresh")
        old_ts = time.time() - 90000
        os.utime(old_orphan, (old_ts, old_ts))

        # Friday 03:29 Beijing -> before schedule, nothing runs
        early = datetime(2026, 12, 4, 3, 29, 0, tzinfo=BEIJING)
        res_early = run_scheduled_maintenance_once(settings, app.state.session_factory, now=early)
        assert res_early["db_backup"] is None
        assert res_early["full_backup"] is None

        # Friday 03:35 Beijing -> daily DB backup + orphan cleanup runs once
        due_daily = datetime(2026, 12, 4, 3, 35, 0, tzinfo=BEIJING)
        res_daily = run_scheduled_maintenance_once(settings, app.state.session_factory, now=due_daily)
        assert res_daily["db_backup"] is not None
        assert res_daily["full_backup"] is None
        assert res_daily["orphans_deleted"] == 1
        assert not old_orphan.exists()
        assert fresh_orphan.exists()

        # Second call same day -> no-op
        res_repeat = run_scheduled_maintenance_once(settings, app.state.session_factory, now=due_daily)
        assert res_repeat["db_backup"] is None

        # Sunday 04:05 Beijing -> daily DB + weekly full backup both run once
        sunday = datetime(2026, 12, 6, 4, 5, 0, tzinfo=BEIJING)
        res_sunday = run_scheduled_maintenance_once(settings, app.state.session_factory, now=sunday)
        assert res_sunday["db_backup"] is not None
        assert res_sunday["full_backup"] is not None

        res_sunday_repeat = run_scheduled_maintenance_once(settings, app.state.session_factory, now=sunday)
        assert res_sunday_repeat["db_backup"] is None
        assert res_sunday_repeat["full_backup"] is None

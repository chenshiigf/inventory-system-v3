"""Tests for lossless v1-to-v3 SQLite + uploads migration."""

from __future__ import annotations

import sqlite3
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.main import create_app
from app.services.migrate_v1 import MigrationError, migrate_v1_to_v3
from tests.conftest import TEST_PASSWORD, TEST_PASSWORD_HASH, TEST_SECRET_KEY, TEST_USERNAME


def _webp_bytes(color: tuple[int, int, int] = (80, 160, 90)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", (64, 64), color=color).save(buf, format="WEBP")
    return buf.getvalue()


def _create_synthetic_v1_env(
    root: Path,
    *,
    duplicate_cat: bool = False,
    missing_image: bool = False,
) -> tuple[Path, Path]:
    v1_db = root / "v1_inventory.db"
    v1_uploads = root / "v1_uploads"
    main_dir = v1_uploads / "products" / "main"
    thumbs_dir = v1_uploads / "products" / "thumbs"
    main_dir.mkdir(parents=True)
    thumbs_dir.mkdir(parents=True)

    img_name = "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4.webp"
    if not missing_image:
        (main_dir / img_name).write_bytes(_webp_bytes())
    (thumbs_dir / img_name).write_bytes(_webp_bytes((10, 10, 10)))

    conn = sqlite3.connect(v1_db)
    conn.executescript(
        """
        PRAGMA foreign_keys = ON;
        CREATE TABLE warehouses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name VARCHAR(100) NOT NULL UNIQUE,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        );
        CREATE TABLE categories (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name VARCHAR(100) NOT NULL,
            parent_id INTEGER REFERENCES categories(id),
            sort_order INTEGER NOT NULL DEFAULT 0,
            code VARCHAR(20),
            next_product_sequence INTEGER,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        );
        CREATE TABLE products (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            category_id INTEGER REFERENCES categories(id),
            warehouse_id INTEGER REFERENCES warehouses(id),
            product_code VARCHAR(64),
            original_product_code VARCHAR(100),
            is_active BOOLEAN NOT NULL DEFAULT 1,
            image_path VARCHAR(500),
            thumbnail_path VARCHAR(500),
            size VARCHAR(200) NOT NULL DEFAULT '',
            unit VARCHAR(3),
            price NUMERIC(12, 2),
            remark TEXT,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        );
        CREATE TABLE product_packagings (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
            packing_qty INTEGER,
            carton_count INTEGER NOT NULL DEFAULT 0,
            sort_order INTEGER NOT NULL DEFAULT 0,
            created_at DATETIME NOT NULL,
            updated_at DATETIME NOT NULL
        );
        CREATE TABLE inventory_movements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            product_id INTEGER NOT NULL REFERENCES products(id),
            product_packaging_id INTEGER REFERENCES product_packagings(id) ON DELETE SET NULL,
            warehouse_id INTEGER REFERENCES warehouses(id),
            movement_type VARCHAR(6) NOT NULL,
            quantity INTEGER NOT NULL,
            before_carton_count INTEGER NOT NULL,
            after_carton_count INTEGER NOT NULL,
            packing_qty_snapshot INTEGER,
            unit_snapshot VARCHAR(3),
            remark TEXT,
            created_at DATETIME NOT NULL
        );
        CREATE TABLE product_code_months (
            period_ym VARCHAR(6) PRIMARY KEY,
            next_sequence INTEGER NOT NULL
        );
        CREATE TABLE product_import_batches (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_name VARCHAR(255) NOT NULL,
            file_hash VARCHAR(64) NOT NULL,
            source_row_count INTEGER NOT NULL,
            product_count INTEGER NOT NULL,
            created_at DATETIME NOT NULL
        );
        CREATE TABLE production_numbering_cutovers (
            id INTEGER PRIMARY KEY,
            operation_id TEXT NOT NULL,
            state TEXT NOT NULL,
            document TEXT NOT NULL
        );
        """
    )
    now = "2026-11-15 08:00:00"
    conn.execute("INSERT INTO warehouses VALUES (1, '主仓', 0, ?, ?)", (now, now))
    conn.execute("INSERT INTO categories VALUES (1, 'Home', NULL, 0, '01', NULL, ?, ?)", (now, now))
    if duplicate_cat:
        conn.execute("INSERT INTO categories VALUES (2, 'home', NULL, 1, '02', NULL, ?, ?)", (now, now))
    else:
        conn.execute("INSERT INTO categories VALUES (2, 'Cups', 1, 0, '01', 3, ?, ?)", (now, now))
        conn.execute(
            "INSERT INTO products VALUES (10, 2, 1, '250001', '01-01-001', 1, ?, ?, '18cm', 'pcs', 12.50, '老品', ?, ?)",
            (f"products/main/{img_name}", f"products/thumbs/{img_name}", now, now),
        )
        conn.execute(
            "INSERT INTO products VALUES (11, 2, 1, '250002', NULL, 0, NULL, NULL, '20cm', 'set', 20.00, NULL, ?, ?)",
            (now, now),
        )
        conn.execute("INSERT INTO product_packagings VALUES (5, 10, 12, 7, 0, ?, ?)", (now, now))
        conn.execute("INSERT INTO product_packagings VALUES (6, 11, NULL, -3, 0, ?, ?)", (now, now))
        # Simulate deleted packaging ID 9 so sqlite_sequence is higher than max existing id=6
        conn.execute("UPDATE sqlite_sequence SET seq = 9 WHERE name = 'product_packagings'")
        conn.execute(
            "INSERT INTO inventory_movements VALUES (1, 10, 5, 1, 'IN', 7, 0, 7, 12, 'pcs', 'init', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO inventory_movements VALUES (2, 10, NULL, 1, 'OUT', 1, 1, 0, 24, 'pcs', 'deleted pack', ?)",
            (now,),
        )
        conn.execute(
            "INSERT INTO inventory_movements VALUES (3, 11, 6, 1, 'OUT', 3, 0, -3, NULL, 'set', 'negative stock', ?)",
            (now,),
        )
        conn.execute("INSERT INTO product_code_months VALUES ('202611', 4)")
    conn.commit()
    conn.close()
    return v1_db, v1_uploads


def test_migrate_v1_to_v3_lossless_and_boots_v3_app(tmp_path: Path) -> None:
    v1_db, v1_uploads = _create_synthetic_v1_env(tmp_path / "src")
    target_dir = tmp_path / "v3_data"

    report = migrate_v1_to_v3(v1_db, v1_uploads, target_dir)
    assert report.warehouses == 1
    assert report.categories == 2
    assert report.products == 2
    assert report.active_products == 1
    assert report.packagings == 2
    assert report.total_cartons == 4
    assert report.movements == 3
    assert report.code_months == 1
    assert report.copied_images == 1

    # Thumbnails are NOT migrated
    assert not (target_dir / "uploads" / "products" / "thumbs").exists()
    assert not (target_dir / "uploads" / "products" / "main").exists()
    migrated_img = target_dir / "uploads" / "products" / "a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4.webp"
    assert migrated_img.is_file()

    settings = Settings(
        data_dir=target_dir,
        database_url=f"sqlite:///{(target_dir / 'inventory.db').as_posix()}",
        auth_username=TEST_USERNAME,
        auth_password_hash=TEST_PASSWORD_HASH,
        auth_secret_key=TEST_SECRET_KEY,
        cookie_secure=False,
        backup_enabled=False,
    )
    with TestClient(create_app(settings)) as client:
        client.post("/api/auth/login", json={"username": TEST_USERNAME, "password": TEST_PASSWORD})

        listed = client.get("/api/products?status=all").json()
        assert listed["total"] == 2
        p10, p11 = listed["items"][0], listed["items"][1]
        assert p10["product_code"] == "250001"
        assert p11["total_carton_count"] == -3
        assert client.get("/api/products?status=all&stock_max=-1").json()["total"] == 1
        assert p10["original_product_code"] == "01-01-001"
        assert p10["image_path"] == "products/a1b2c3d4e5f6a1b2c3d4e5f6a1b2c3d4.webp"
        assert client.get(f"/api/uploads/{p10['image_path']}").status_code == 200

        # New packaging added via stock IN must get ID > 9 (preserving v1 sqlite_sequence=9!)
        in_res = client.post(
            "/api/products/10/stock/in",
            json={"packing_qty": 36, "quantity": 1},
        )
        assert in_res.status_code == 201
        assert in_res.json()["product_packaging_id"] == 10

        movements = client.get("/api/inventory-movements?search=01-01-001").json()
        assert movements["total"] == 3

        quote = client.post(
            "/api/products/batch/export-quote",
            json={"product_ids": [10], "template": "domestic"},
        )
        assert quote.status_code == 200


def test_migrate_v1_detects_case_insensitive_duplicate_categories_and_missing_images(
    tmp_path: Path,
) -> None:
    dup_db, dup_uploads = _create_synthetic_v1_env(tmp_path / "dup", duplicate_cat=True)
    with pytest.raises(MigrationError, match="Duplicate category"):
        migrate_v1_to_v3(dup_db, dup_uploads, tmp_path / "out1")
    assert not (tmp_path / "out1").exists()

    miss_db, miss_uploads = _create_synthetic_v1_env(tmp_path / "miss", missing_image=True)
    with pytest.raises(MigrationError, match="Missing v1 product image"):
        migrate_v1_to_v3(miss_db, miss_uploads, tmp_path / "out2")
    assert not (tmp_path / "out2").exists()

"""Lossless offline migration from Inventory System v1 SQLite DB + uploads to v3."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from alembic import command
from alembic.config import Config

from app.config import API_DIR
from app.services.backup import SQLITE_SIDECARS, check_sqlite_integrity


class MigrationError(RuntimeError):
    """Raised when v1 source validation, conflict detection, or verification fails."""


@dataclass(frozen=True)
class MigrationReport:
    warehouses: int
    categories: int
    products: int
    active_products: int
    packagings: int
    total_cartons: int
    movements: int
    code_months: int
    copied_images: int
    target_db: Path
    target_uploads: Path


def _is_link_or_junction(path: Path) -> bool:
    is_junction = getattr(path, "is_junction", None)
    return path.is_symlink() or (callable(is_junction) and is_junction())


def _dir_has_files(path: Path) -> bool:
    if not path.is_dir():
        return False
    return any(entry.is_file() for entry in path.rglob("*"))


def _resolve_v1_image(
    v1_uploads_dir: Path,
    raw_image_path: str | None,
) -> tuple[str | None, Path | None]:
    if raw_image_path is None:
        return None, None
    normalized = raw_image_path.strip().replace("\\", "/")
    if not normalized:
        return None, None
    posix_path = PurePosixPath(normalized)
    if (
        posix_path.is_absolute()
        or ":" in normalized
        or "\x00" in normalized
        or any(part in {"", ".", ".."} for part in posix_path.parts)
    ):
        raise MigrationError(f"Unsafe v1 image_path: {raw_image_path!r}")

    source_root = v1_uploads_dir.resolve()
    source_file = (source_root / Path(*posix_path.parts)).resolve()
    try:
        source_file.relative_to(source_root)
    except ValueError as exc:
        raise MigrationError(f"v1 image_path escapes uploads root: {raw_image_path!r}") from exc

    target_rel = f"products/{posix_path.name}"
    return target_rel, source_file


def _run_v3_alembic_upgrade(target_db_path: Path) -> None:
    alembic_cfg = Config(str(API_DIR / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(API_DIR / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", f"sqlite:///{target_db_path.as_posix()}")
    command.upgrade(alembic_cfg, "head")


def migrate_v1_to_v3(
    v1_db_path: Path,
    v1_uploads_dir: Path,
    target_data_dir: Path,
    *,
    force: bool = False,
) -> MigrationReport:
    source_db = v1_db_path.expanduser().resolve()
    source_uploads = v1_uploads_dir.expanduser().resolve()
    target_dir = target_data_dir.expanduser().resolve()

    if _is_link_or_junction(v1_db_path) or not source_db.is_file():
        raise MigrationError(f"v1 database file does not exist: {v1_db_path}")
    if _is_link_or_junction(v1_uploads_dir) or not source_uploads.is_dir():
        raise MigrationError(f"v1 uploads directory does not exist: {v1_uploads_dir}")
    if _is_link_or_junction(target_data_dir):
        raise MigrationError("Target data directory must not be a symlink.")
    if target_dir.parent == target_dir:
        raise MigrationError("Filesystem root cannot be a migration target.")

    try:
        check_sqlite_integrity(source_db)
    except Exception as exc:
        raise MigrationError(f"v1 database integrity check failed: {exc}") from exc

    target_db = target_dir / "inventory.db"
    target_uploads = target_dir / "uploads"
    has_existing_db = target_db.exists() or target_db.is_symlink()
    has_nonempty_uploads = _dir_has_files(target_uploads) or target_uploads.is_symlink()
    if (has_existing_db or has_nonempty_uploads) and not force:
        raise MigrationError(
            "Target directory already contains inventory.db or non-empty uploads; "
            "pass force=True (--force) to replace."
        )

    # 1. Read all v1 rows read-only.
    src_conn = sqlite3.connect(f"{source_db.as_uri()}?mode=ro", uri=True, timeout=30)
    src_conn.row_factory = sqlite3.Row
    try:
        existing_tables = {
            row[0]
            for row in src_conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        required_tables = {
            "warehouses",
            "categories",
            "products",
            "product_packagings",
            "inventory_movements",
        }
        missing_tables = required_tables - existing_tables
        if missing_tables:
            raise MigrationError(
                f"v1 database is missing required table(s): {', '.join(sorted(missing_tables))}"
            )

        warehouses = src_conn.execute(
            "SELECT id, name, sort_order, created_at, updated_at FROM warehouses ORDER BY id"
        ).fetchall()
        categories = src_conn.execute(
            "SELECT id, name, parent_id, sort_order, created_at, updated_at FROM categories ORDER BY id"
        ).fetchall()
        products = src_conn.execute(
            "SELECT id, category_id, warehouse_id, product_code, original_product_code, "
            "is_active, image_path, size, unit, price, remark, created_at, updated_at "
            "FROM products ORDER BY id"
        ).fetchall()
        packagings = src_conn.execute(
            "SELECT id, product_id, packing_qty, carton_count, sort_order, created_at, updated_at "
            "FROM product_packagings ORDER BY id"
        ).fetchall()
        movements = src_conn.execute(
            "SELECT id, product_id, product_packaging_id, warehouse_id, movement_type, quantity, "
            "before_carton_count, after_carton_count, packing_qty_snapshot, unit_snapshot, "
            "remark, created_at FROM inventory_movements ORDER BY id"
        ).fetchall()
        code_months = (
            src_conn.execute(
                "SELECT period_ym, next_sequence FROM product_code_months ORDER BY period_ym"
            ).fetchall()
            if "product_code_months" in existing_tables
            else []
        )
        v1_pack_seq = 0
        if "sqlite_sequence" in existing_tables:
            seq_row = src_conn.execute(
                "SELECT seq FROM sqlite_sequence WHERE name='product_packagings'"
            ).fetchone()
            if seq_row is not None and seq_row["seq"] is not None:
                v1_pack_seq = int(seq_row["seq"])
    finally:
        src_conn.close()

    # 2. Pre-flight conflict & image validation.
    seen_warehouses: set[str] = set()
    for row in warehouses:
        key = str(row["name"]).strip().casefold()
        if key in seen_warehouses:
            raise MigrationError(f"Duplicate warehouse name (case-insensitive): {row['name']!r}")
        seen_warehouses.add(key)

    seen_categories: set[tuple[int | None, str]] = set()
    for row in categories:
        key = (row["parent_id"], str(row["name"]).strip().casefold())
        if key in seen_categories:
            raise MigrationError(
                f"Duplicate category name (case-insensitive) under parent={row['parent_id']}: {row['name']!r}"
            )
        seen_categories.add(key)

    missing_images: list[str] = []
    image_copies: dict[str, Path] = {}
    migrated_products: list[tuple] = []
    for row in products:
        target_rel, source_file = _resolve_v1_image(source_uploads, row["image_path"])
        if target_rel is not None:
            assert source_file is not None
            if not source_file.is_file():
                missing_images.append(f"product_id={row['id']} ({row['image_path']})")
            else:
                previous_src = image_copies.get(target_rel)
                if previous_src is not None and previous_src != source_file:
                    if previous_src.read_bytes() != source_file.read_bytes():
                        raise MigrationError(
                            f"Two different v1 images map to the same target filename {target_rel}"
                        )
                image_copies[target_rel] = source_file
        migrated_products.append(
            (
                row["id"],
                row["category_id"],
                row["warehouse_id"],
                row["product_code"],
                row["original_product_code"],
                row["is_active"],
                target_rel,
                row["size"],
                row["unit"],
                row["price"],
                row["remark"],
                row["created_at"],
                row["updated_at"],
            )
        )

    if missing_images:
        raise MigrationError(
            "Missing v1 product image file(s): " + ", ".join(missing_images[:10])
        )

    # 3. Stage v3 DB and uploads in sibling temporary directory.
    target_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(
        tempfile.mkdtemp(prefix=f".{target_dir.name}.migrate-", suffix=".tmp", dir=target_dir.parent)
    )
    rollback_dir: Path | None = None
    moved_names: list[str] = []
    installed_names: list[str] = []
    target_created = False

    try:
        staged_db = staging_dir / "inventory.db"
        staged_uploads = staging_dir / "uploads"
        staged_products_dir = staged_uploads / "products"
        staged_products_dir.mkdir(parents=True, exist_ok=True)

        _run_v3_alembic_upgrade(staged_db)

        dst_conn = sqlite3.connect(staged_db, timeout=30)
        try:
            dst_conn.execute("PRAGMA foreign_keys=ON")
            dst_conn.execute("BEGIN IMMEDIATE")
            dst_conn.executemany(
                "INSERT INTO warehouses (id, name, sort_order, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?)",
                [
                    (r["id"], r["name"], r["sort_order"], r["created_at"], r["updated_at"])
                    for r in warehouses
                ],
            )
            dst_conn.executemany(
                "INSERT INTO categories (id, name, parent_id, sort_order, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [
                    (r["id"], r["name"], r["parent_id"], r["sort_order"], r["created_at"], r["updated_at"])
                    for r in categories
                ],
            )
            dst_conn.executemany(
                "INSERT INTO products (id, category_id, warehouse_id, product_code, "
                "original_product_code, is_active, image_path, size, unit, price, remark, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                migrated_products,
            )
            dst_conn.executemany(
                "INSERT INTO product_packagings (id, product_id, packing_qty, carton_count, "
                "sort_order, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        r["id"],
                        r["product_id"],
                        r["packing_qty"],
                        r["carton_count"],
                        r["sort_order"],
                        r["created_at"],
                        r["updated_at"],
                    )
                    for r in packagings
                ],
            )
            dst_conn.executemany(
                "INSERT INTO inventory_movements (id, product_id, product_packaging_id, warehouse_id, "
                "movement_type, quantity, before_carton_count, after_carton_count, "
                "packing_qty_snapshot, unit_snapshot, remark, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [
                    (
                        r["id"],
                        r["product_id"],
                        r["product_packaging_id"],
                        r["warehouse_id"],
                        r["movement_type"],
                        r["quantity"],
                        r["before_carton_count"],
                        r["after_carton_count"],
                        r["packing_qty_snapshot"],
                        r["unit_snapshot"],
                        r["remark"],
                        r["created_at"],
                    )
                    for r in movements
                ],
            )
            dst_conn.executemany(
                "INSERT INTO product_code_months (period_ym, next_sequence) VALUES (?, ?)",
                [(r["period_ym"], r["next_sequence"]) for r in code_months],
            )

            max_pack_id = max((int(r["id"]) for r in packagings), default=0)
            target_seq = max(v1_pack_seq, max_pack_id)
            if target_seq > 0:
                updated = dst_conn.execute(
                    "UPDATE sqlite_sequence SET seq = max(seq, ?) WHERE name = 'product_packagings'",
                    (target_seq,),
                )
                if updated.rowcount == 0:
                    dst_conn.execute(
                        "INSERT INTO sqlite_sequence (name, seq) VALUES ('product_packagings', ?)",
                        (target_seq,),
                    )

            dst_conn.commit()
        except Exception:
            dst_conn.rollback()
            raise
        finally:
            dst_conn.close()

        for target_rel, source_file in image_copies.items():
            dest_file = staged_uploads / PurePosixPath(target_rel)
            shutil.copy2(source_file, dest_file)

        # 4. Post-migration verification on staged DB & uploads.
        check_sqlite_integrity(staged_db)
        expected_active = sum(1 for r in products if r["is_active"])
        expected_cartons = sum(int(r["carton_count"]) for r in packagings)

        verify_conn = sqlite3.connect(f"{staged_db.as_uri()}?mode=ro", uri=True, timeout=30)
        try:
            checks = {
                "warehouses": (len(warehouses), verify_conn.execute("SELECT count(*) FROM warehouses").fetchone()[0]),
                "categories": (len(categories), verify_conn.execute("SELECT count(*) FROM categories").fetchone()[0]),
                "products": (len(products), verify_conn.execute("SELECT count(*) FROM products").fetchone()[0]),
                "active_products": (expected_active, verify_conn.execute("SELECT count(*) FROM products WHERE is_active=1").fetchone()[0]),
                "packagings": (len(packagings), verify_conn.execute("SELECT count(*) FROM product_packagings").fetchone()[0]),
                "total_cartons": (expected_cartons, verify_conn.execute("SELECT COALESCE(SUM(carton_count), 0) FROM product_packagings").fetchone()[0]),
                "movements": (len(movements), verify_conn.execute("SELECT count(*) FROM inventory_movements").fetchone()[0]),
                "code_months": (len(code_months), verify_conn.execute("SELECT count(*) FROM product_code_months").fetchone()[0]),
            }
            for label, (exp, act) in checks.items():
                if exp != act:
                    raise MigrationError(f"Post-migration count mismatch for {label}: expected {exp}, got {act}")
            for (rel_path,) in verify_conn.execute(
                "SELECT image_path FROM products WHERE image_path IS NOT NULL"
            ).fetchall():
                dest_file = staged_uploads / PurePosixPath(rel_path)
                if not dest_file.is_file() or dest_file.stat().st_size != image_copies[rel_path].stat().st_size:
                    raise MigrationError(f"Copied image verification failed for {rel_path}")
        finally:
            verify_conn.close()

        # 5. Atomic install into target_data_dir.
        if not target_dir.exists():
            target_dir.mkdir()
            target_created = True

        existing_names: list[str] = []
        if target_db.exists() or target_db.is_symlink():
            existing_names.append("inventory.db")
        for suffix in SQLITE_SIDECARS:
            sidecar = target_dir / f"inventory.db{suffix}"
            if sidecar.exists() or sidecar.is_symlink():
                existing_names.append(sidecar.name)
        if target_uploads.exists() or target_uploads.is_symlink():
            existing_names.append("uploads")

        if existing_names:
            rollback_dir = Path(
                tempfile.mkdtemp(
                    prefix=f".{target_dir.name}.migrate-rollback-",
                    suffix=".tmp",
                    dir=target_dir.parent,
                )
            )
            for name in existing_names:
                os.replace(target_dir / name, rollback_dir / name)
                moved_names.append(name)

        os.replace(staged_db, target_db)
        installed_names.append("inventory.db")
        os.replace(staged_uploads, target_uploads)
        installed_names.append("uploads")

        # Clean up staged SQLite WAL/SHM created by Alembic during upgrade if any
        for suffix in SQLITE_SIDECARS:
            sidecar = target_dir / f"inventory.db{suffix}"
            if sidecar.exists():
                sidecar.unlink()
        check_sqlite_integrity(target_db)

    except Exception as exc:
        for name in reversed(installed_names):
            target_item = target_dir / name
            if target_item.is_symlink() or target_item.is_file():
                target_item.unlink(missing_ok=True)
            elif target_item.exists():
                shutil.rmtree(target_item, ignore_errors=True)
        if rollback_dir is not None:
            for name in reversed(moved_names):
                os.replace(rollback_dir / name, target_dir / name)
            shutil.rmtree(rollback_dir, ignore_errors=True)
        if target_created:
            try:
                target_dir.rmdir()
            except OSError:
                pass
        shutil.rmtree(staging_dir, ignore_errors=True)
        if isinstance(exc, MigrationError):
            raise
        raise MigrationError(f"Migration failed: {exc}") from exc

    for directory in (rollback_dir, staging_dir):
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)

    return MigrationReport(
        warehouses=len(warehouses),
        categories=len(categories),
        products=len(products),
        active_products=expected_active,
        packagings=len(packagings),
        total_cartons=expected_cartons,
        movements=len(movements),
        code_months=len(code_months),
        copied_images=len(image_copies),
        target_db=target_db,
        target_uploads=target_uploads,
    )

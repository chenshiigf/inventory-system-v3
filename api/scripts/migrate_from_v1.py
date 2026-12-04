"""Offline CLI to migrate Inventory System v1 database + uploads to v3."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

API_DIR = Path(__file__).resolve().parent.parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from app.services.migrate_v1 import MigrationError, migrate_v1_to_v3  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Migrate Inventory System v1 SQLite database and uploads to v3."
    )
    parser.add_argument("--v1-db", type=Path, required=True, help="Path to v1 inventory.db backup.")
    parser.add_argument("--v1-uploads", type=Path, required=True, help="Path to v1 uploads directory.")
    parser.add_argument(
        "--target-data-dir",
        type=Path,
        required=True,
        help="Target v3 DATA_DIR (receives inventory.db and uploads/).",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Replace existing inventory.db / uploads in target directory.",
    )
    args = parser.parse_args(argv)

    try:
        report = migrate_v1_to_v3(
            args.v1_db,
            args.v1_uploads,
            args.target_data_dir,
            force=args.force,
        )
    except MigrationError as exc:
        print(f"Migration error: {exc}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "warehouses": report.warehouses,
                "categories": report.categories,
                "products": report.products,
                "active_products": report.active_products,
                "packagings": report.packagings,
                "total_cartons": report.total_cartons,
                "movements": report.movements,
                "code_months": report.code_months,
                "copied_images": report.copied_images,
                "target_db": str(report.target_db),
                "target_uploads": str(report.target_uploads),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

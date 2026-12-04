"""Manual CLI for creating DB or full backups."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

API_DIR = Path(__file__).resolve().parent.parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from app.config import Settings  # noqa: E402
from app.services.backup import (  # noqa: E402
    BackupError,
    create_db_backup,
    create_full_backup,
    prune_backups,
)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Create an Inventory System v3 backup.")
    parser.add_argument("--mode", choices=("db", "full"), default="db")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--database-url", default=None)
    parser.add_argument("--prune", action="store_true", help="Prune expired backups afterward.")
    args = parser.parse_args(argv)

    base = Settings.from_env()
    data_dir = args.data_dir.expanduser().resolve() if args.data_dir else base.data_dir
    database_url = args.database_url or (
        f"sqlite:///{(data_dir / 'inventory.db').as_posix()}" if args.data_dir else base.database_url
    )
    backups_dir = data_dir / "backups"
    uploads_dir = data_dir / "uploads"

    try:
        if args.mode == "db":
            result = create_db_backup(backups_dir, database_url=database_url)
        else:
            result = create_full_backup(
                backups_dir,
                database_url=database_url,
                uploads_dir=uploads_dir,
            )
        pruned = (
            prune_backups(
                backups_dir,
                db_retention_days=base.backup_db_retention_days,
                full_retention_weeks=base.backup_full_retention_weeks,
            )
            if args.prune
            else {"db": 0, "full": 0}
        )
    except BackupError as exc:
        print(f"Backup error: {exc}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "backup_dir": str(result.backup_dir),
                "kind": result.kind,
                "uploads_file_count": result.uploads_file_count,
                "pruned": pruned,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

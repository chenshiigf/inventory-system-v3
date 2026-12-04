"""Offline CLI for restoring a verified DB or full backup."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

API_DIR = Path(__file__).resolve().parent.parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from app.services.backup import BackupError, restore_backup  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Restore an Inventory System v3 backup.")
    parser.add_argument("--backup", type=Path, required=True, help="Backup directory path.")
    parser.add_argument("--target", type=Path, required=True, help="Target DATA_DIR path.")
    parser.add_argument("--force", action="store_true", help="Overwrite existing DB/uploads.")
    args = parser.parse_args(argv)

    try:
        result = restore_backup(args.backup, args.target, force=args.force)
    except BackupError as exc:
        print(f"Restore error: {exc}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "target_dir": str(result.target_dir),
                "kind": result.kind,
                "database_integrity": result.database_integrity,
                "uploads_file_count": result.uploads_file_count,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

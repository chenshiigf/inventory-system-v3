"""Online SQLite backup, full archive backup, retention pruning, and atomic restore."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import tarfile
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any, Literal

from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker

from app.config import Settings
from app.services.images import cleanup_orphan_images
from app.services.product_codes import BEIJING


BACKUP_VERSION = 3
DATABASE_FILENAME = "inventory.db"
UPLOADS_ARCHIVE = "uploads.tar.gz"
MANIFEST_FILENAME = "manifest.json"
CHUNK_SIZE = 1024 * 1024
BACKUP_DIR_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{6}$")
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
WINDOWS_RESERVED_NAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    *(f"COM{number}" for number in range(1, 10)),
    *(f"LPT{number}" for number in range(1, 10)),
}

logger = logging.getLogger(__name__)


class BackupError(RuntimeError):
    """Expected backup, validation, or restore error."""


@dataclass(frozen=True)
class BackupResult:
    backup_dir: Path
    kind: Literal["db", "full"]
    uploads_file_count: int


@dataclass(frozen=True)
class RestoreResult:
    target_dir: Path
    kind: Literal["db", "full"]
    database_integrity: str
    uploads_file_count: int


def _is_link_or_junction(path: Path) -> bool:
    is_junction = getattr(path, "is_junction", None)
    return path.is_symlink() or (callable(is_junction) and is_junction())


def _beijing_time(dt: datetime | None = None) -> datetime:
    current = dt or datetime.now(timezone.utc)
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)
    return current.astimezone(BEIJING)


def resolve_sqlite_database_path(database_url: str) -> Path:
    try:
        parsed_url = make_url(database_url)
    except Exception as exc:
        raise BackupError(f"Invalid DATABASE_URL: {exc}") from exc

    if parsed_url.get_backend_name() != "sqlite":
        raise BackupError("Only file-backed SQLite DATABASE_URL values are supported.")
    database_name = parsed_url.database
    if (
        not database_name
        or database_name == ":memory:"
        or database_name.startswith("file:")
    ):
        raise BackupError("DATABASE_URL must point to a file-backed SQLite database.")

    database_path = Path(database_name).expanduser()
    if not database_path.is_absolute():
        database_path = Path.cwd() / database_path
    return database_path.resolve()


def _readonly_sqlite_connection(database_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(
        f"{database_path.as_uri()}?mode=ro",
        uri=True,
        timeout=30,
    )


def check_sqlite_integrity(database_path: Path) -> None:
    connection: sqlite3.Connection | None = None
    try:
        connection = _readonly_sqlite_connection(database_path)
        integrity = connection.execute("PRAGMA integrity_check").fetchall()
        if integrity != [("ok",)]:
            details = "; ".join(str(row[0]) for row in integrity[:5]) or "no result"
            raise BackupError(f"SQLite integrity_check failed: {details}")
        connection.execute("PRAGMA foreign_keys=ON")
        fk_violations = connection.execute("PRAGMA foreign_key_check").fetchall()
        if fk_violations:
            raise BackupError(
                f"SQLite foreign_key_check failed ({len(fk_violations)} violation(s))."
            )
    except sqlite3.Error as exc:
        raise BackupError(f"SQLite integrity check failed: {exc}") from exc
    finally:
        if connection is not None:
            connection.close()


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        while chunk := source.read(CHUNK_SIZE):
            digest.update(chunk)
    return digest.hexdigest()


def _walk_uploads(uploads_dir: Path) -> Iterator[tuple[Path, str, bool]]:
    if _is_link_or_junction(uploads_dir):
        raise BackupError("The uploads directory must not be a symlink.")
    if not uploads_dir.is_dir():
        raise BackupError(f"Uploads directory does not exist: {uploads_dir}")

    yield uploads_dir, "uploads", True

    def visit(directory: Path, relative_directory: str) -> Iterator[tuple[Path, str, bool]]:
        try:
            with os.scandir(directory) as scan:
                entries = sorted(scan, key=lambda entry: entry.name)
        except OSError as exc:
            raise BackupError(f"Could not read uploads directory {directory}: {exc}") from exc

        for entry in entries:
            entry_path = Path(entry.path)
            relative_path = f"{relative_directory}/{entry.name}"
            if entry.is_symlink() or _is_link_or_junction(entry_path):
                raise BackupError(f"Symlinks are not supported in uploads: {entry_path}")
            if entry.is_dir(follow_symlinks=False):
                yield entry_path, relative_path, True
                yield from visit(entry_path, relative_path)
            elif entry.is_file(follow_symlinks=False):
                yield entry_path, relative_path, False
            else:
                raise BackupError(f"Unsupported non-file entry in uploads: {entry_path}")

    yield from visit(uploads_dir, "uploads")


def _validate_archive_members(
    members: list[tarfile.TarInfo],
) -> list[tuple[tarfile.TarInfo, tuple[str, ...], bool]]:
    validated: list[tuple[tarfile.TarInfo, tuple[str, ...], bool]] = []
    seen: set[str] = set()
    member_types: dict[tuple[str, ...], bool] = {}

    for member in members:
        raw_name = member.name
        if not raw_name or "\\" in raw_name or "\x00" in raw_name:
            raise BackupError(f"Unsafe path in uploads archive: {raw_name!r}")
        if member.isdir() and raw_name.endswith("/"):
            raw_name = raw_name[:-1]
        raw_parts = raw_name.split("/")
        if (
            raw_name.startswith("/")
            or PurePosixPath(raw_name).is_absolute()
            or PureWindowsPath(raw_name).is_absolute()
            or PureWindowsPath(raw_name).drive
            or any(":" in part for part in raw_parts)
            or any(part in {"", ".", ".."} for part in raw_parts)
        ):
            raise BackupError(f"Unsafe path in uploads archive: {member.name!r}")
        if any(
            part.endswith((".", " "))
            or any(ord(character) < 32 for character in part)
            or PureWindowsPath(part).stem.upper() in WINDOWS_RESERVED_NAMES
            for part in raw_parts
        ):
            raise BackupError(f"Unsafe path in uploads archive: {member.name!r}")

        parts = tuple(raw_parts)
        if parts[0] != "uploads":
            raise BackupError(f"Unexpected path outside uploads in archive: {member.name!r}")
        collision_key = "/".join(parts).casefold()
        if collision_key in seen:
            raise BackupError(f"Duplicate path in uploads archive: {member.name!r}")
        seen.add(collision_key)

        if member.isdir():
            is_directory = True
        elif member.isfile():
            is_directory = False
            if member.size < 0:
                raise BackupError(f"Invalid file size in uploads archive: {member.name!r}")
        else:
            raise BackupError(
                f"Links and special files are not allowed in uploads archive: {member.name!r}"
            )
        member_types[parts] = is_directory
        validated.append((member, parts, is_directory))

    if member_types.get(("uploads",)) is not True:
        raise BackupError("Uploads archive is missing its uploads root.")

    for _member, parts, _is_directory in validated:
        for length in range(1, len(parts)):
            ancestor = parts[:length]
            if ancestor in member_types and not member_types[ancestor]:
                raise BackupError(
                    f"A file is used as a parent directory in uploads archive: {'/'.join(ancestor)}"
                )
    return validated


def _process_upload_archive(
    archive_path: Path,
    *,
    extraction_directory: Path | None = None,
) -> int:
    try:
        with tarfile.open(archive_path, mode="r:gz") as archive:
            validated_members = _validate_archive_members(archive.getmembers())
            if extraction_directory is not None:
                extraction_directory.mkdir(parents=True, exist_ok=True)
            file_count = 0
            for member, parts, is_directory in validated_members:
                destination = (
                    extraction_directory.joinpath(*parts)
                    if extraction_directory is not None
                    else None
                )
                if is_directory:
                    if destination is not None:
                        destination.mkdir(parents=True, exist_ok=True)
                    continue
                source = archive.extractfile(member)
                if source is None:
                    raise BackupError(f"Could not read archived file: {member.name}")
                with source:
                    if destination is None:
                        while source.read(CHUNK_SIZE):
                            pass
                    else:
                        destination.parent.mkdir(parents=True, exist_ok=True)
                        with destination.open("xb") as output:
                            shutil.copyfileobj(source, output, length=CHUNK_SIZE)
                file_count += 1
            return file_count
    except BackupError:
        raise
    except (OSError, tarfile.TarError, EOFError) as exc:
        raise BackupError(f"Could not read uploads archive {archive_path}: {exc}") from exc


def _manifest_hash(manifest: dict[str, Any], name: str) -> str:
    value = manifest.get(name)
    if (
        not isinstance(value, str)
        or len(value) != 64
        or any(character not in "0123456789abcdef" for character in value)
    ):
        raise BackupError(f"Backup manifest has an invalid {name} value.")
    return value


def _manifest_nonnegative_int(manifest: dict[str, Any], name: str) -> int:
    value = manifest.get(name)
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise BackupError(f"Backup manifest has an invalid {name} value.")
    return value


def validate_backup(backup_dir: Path, *, allow_temporary: bool = False) -> dict[str, Any]:
    backup_dir = backup_dir.expanduser()
    if _is_link_or_junction(backup_dir):
        raise BackupError("Backup directory must not be a symlink.")
    if not allow_temporary and backup_dir.name.endswith(".tmp"):
        raise BackupError("Incomplete .tmp directories are not valid backups.")
    backup_dir = backup_dir.resolve()
    if not backup_dir.is_dir():
        raise BackupError(f"Backup directory does not exist: {backup_dir}")

    manifest_path = backup_dir / MANIFEST_FILENAME
    database_path = backup_dir / DATABASE_FILENAME
    for path in (manifest_path, database_path):
        if _is_link_or_junction(path) or not path.is_file():
            raise BackupError(f"Backup file is missing: {path.name}")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise BackupError(f"Could not read backup manifest: {exc}") from exc

    if not isinstance(manifest, dict) or manifest.get("backup_version") != BACKUP_VERSION:
        raise BackupError("Unsupported or invalid backup manifest version.")
    kind = manifest.get("kind")
    if kind not in {"db", "full"}:
        raise BackupError("Backup manifest has an invalid kind.")
    if manifest.get("database_filename") != DATABASE_FILENAME:
        raise BackupError("Backup manifest has an unexpected database filename.")
    if not isinstance(manifest.get("created_at"), str) or not manifest["created_at"]:
        raise BackupError("Backup manifest is missing created_at.")

    database_size = _manifest_nonnegative_int(manifest, "database_size")
    database_hash = _manifest_hash(manifest, "database_sha256")
    if database_path.stat().st_size != database_size:
        raise BackupError("Backup database size does not match manifest.")
    if _sha256_file(database_path) != database_hash:
        raise BackupError("Backup database SHA-256 does not match manifest.")
    check_sqlite_integrity(database_path)

    if kind == "full":
        archive_path = backup_dir / UPLOADS_ARCHIVE
        if _is_link_or_junction(archive_path) or not archive_path.is_file():
            raise BackupError(f"Backup file is missing: {UPLOADS_ARCHIVE}")
        if manifest.get("uploads_archive") != UPLOADS_ARCHIVE:
            raise BackupError("Backup manifest has an unexpected uploads archive.")
        archive_size = _manifest_nonnegative_int(manifest, "uploads_archive_size")
        expected_count = _manifest_nonnegative_int(manifest, "uploads_file_count")
        archive_hash = _manifest_hash(manifest, "uploads_sha256")
        if archive_path.stat().st_size != archive_size:
            raise BackupError("Uploads archive size does not match manifest.")
        if _sha256_file(archive_path) != archive_hash:
            raise BackupError("Uploads archive SHA-256 does not match manifest.")
        actual_count = _process_upload_archive(archive_path)
        if actual_count != expected_count:
            raise BackupError(
                f"Uploads file count mismatch: expected {expected_count}, found {actual_count}."
            )

    return manifest


def _snapshot_sqlite(source_database: Path, snapshot_path: Path) -> None:
    source_conn: sqlite3.Connection | None = None
    snapshot_conn: sqlite3.Connection | None = None
    try:
        source_conn = _readonly_sqlite_connection(source_database)
        snapshot_conn = sqlite3.connect(snapshot_path)
        source_conn.backup(snapshot_conn)
        snapshot_conn.commit()
    except sqlite3.Error as exc:
        raise BackupError(f"Could not create SQLite snapshot: {exc}") from exc
    finally:
        if source_conn is not None:
            source_conn.close()
        if snapshot_conn is not None:
            snapshot_conn.close()


def _prepare_backup_staging(
    backups_dir: Path,
    *,
    kind: Literal["db", "full"],
    created_at: datetime | None,
) -> tuple[datetime, Path, Path]:
    timestamp = _beijing_time(created_at)
    backup_name = timestamp.strftime("%Y-%m-%d_%H%M%S")
    kind_dir = backups_dir.expanduser().resolve() / kind
    final_dir = kind_dir / backup_name
    tmp_dir = kind_dir / f"{backup_name}.tmp"
    if final_dir.exists() or tmp_dir.exists():
        raise BackupError(f"Backup destination already exists for timestamp {backup_name}.")
    try:
        kind_dir.mkdir(parents=True, exist_ok=True)
        tmp_dir.mkdir()
    except OSError as exc:
        raise BackupError(f"Could not create backup directory {kind_dir}: {exc}") from exc
    return timestamp, tmp_dir, final_dir


def create_db_backup(
    backups_dir: Path,
    *,
    database_url: str,
    created_at: datetime | None = None,
) -> BackupResult:
    source_database = resolve_sqlite_database_path(database_url)
    if not source_database.is_file():
        raise BackupError(f"Source database does not exist: {source_database}")

    timestamp, tmp_dir, final_dir = _prepare_backup_staging(
        backups_dir, kind="db", created_at=created_at
    )
    try:
        snapshot_path = tmp_dir / DATABASE_FILENAME
        _snapshot_sqlite(source_database, snapshot_path)
        check_sqlite_integrity(snapshot_path)

        manifest = {
            "backup_version": BACKUP_VERSION,
            "kind": "db",
            "created_at": timestamp.isoformat(),
            "database_filename": DATABASE_FILENAME,
            "database_size": snapshot_path.stat().st_size,
            "database_sha256": _sha256_file(snapshot_path),
        }
        (tmp_dir / MANIFEST_FILENAME).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        validate_backup(tmp_dir, allow_temporary=True)
        tmp_dir.rename(final_dir)
        return BackupResult(final_dir, "db", 0)
    except Exception as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if isinstance(exc, BackupError):
            raise
        raise BackupError(f"DB backup failed: {exc}") from exc


def create_full_backup(
    backups_dir: Path,
    *,
    database_url: str,
    uploads_dir: Path,
    created_at: datetime | None = None,
) -> BackupResult:
    source_database = resolve_sqlite_database_path(database_url)
    if not source_database.is_file():
        raise BackupError(f"Source database does not exist: {source_database}")

    configured_uploads = uploads_dir.expanduser()
    if _is_link_or_junction(configured_uploads) or not configured_uploads.is_dir():
        raise BackupError(f"Uploads directory does not exist: {configured_uploads}")
    source_uploads = configured_uploads.resolve()

    timestamp, tmp_dir, final_dir = _prepare_backup_staging(
        backups_dir, kind="full", created_at=created_at
    )
    try:
        snapshot_path = tmp_dir / DATABASE_FILENAME
        archive_path = tmp_dir / UPLOADS_ARCHIVE
        _snapshot_sqlite(source_database, snapshot_path)
        check_sqlite_integrity(snapshot_path)

        uploads_file_count = 0
        try:
            with tarfile.open(archive_path, mode="w:gz", compresslevel=6) as archive:
                for path, archive_name, is_directory in _walk_uploads(source_uploads):
                    archive.add(path, arcname=archive_name, recursive=False)
                    if not is_directory:
                        uploads_file_count += 1
        except BackupError:
            raise
        except (OSError, tarfile.TarError) as exc:
            raise BackupError(f"Could not archive uploads: {exc}") from exc

        manifest = {
            "backup_version": BACKUP_VERSION,
            "kind": "full",
            "created_at": timestamp.isoformat(),
            "database_filename": DATABASE_FILENAME,
            "database_size": snapshot_path.stat().st_size,
            "database_sha256": _sha256_file(snapshot_path),
            "uploads_archive": UPLOADS_ARCHIVE,
            "uploads_file_count": uploads_file_count,
            "uploads_archive_size": archive_path.stat().st_size,
            "uploads_sha256": _sha256_file(archive_path),
        }
        (tmp_dir / MANIFEST_FILENAME).write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        validate_backup(tmp_dir, allow_temporary=True)
        tmp_dir.rename(final_dir)
        return BackupResult(final_dir, "full", uploads_file_count)
    except Exception as exc:
        shutil.rmtree(tmp_dir, ignore_errors=True)
        if isinstance(exc, BackupError):
            raise
        raise BackupError(f"Full backup failed: {exc}") from exc


def prune_backups(
    backups_dir: Path,
    *,
    db_retention_days: int = 14,
    full_retention_weeks: int = 8,
    now: datetime | None = None,
) -> dict[str, int]:
    current = _beijing_time(now)
    root = backups_dir.expanduser().resolve()
    cutoffs = {
        "db": current - timedelta(days=db_retention_days),
        "full": current - timedelta(weeks=full_retention_weeks),
    }
    deleted = {"db": 0, "full": 0}
    for kind, cutoff in cutoffs.items():
        kind_dir = root / kind
        if not kind_dir.is_dir():
            continue
        for entry in kind_dir.iterdir():
            if not entry.is_dir() or _is_link_or_junction(entry):
                continue
            if not BACKUP_DIR_PATTERN.fullmatch(entry.name):
                continue
            entry_dt = datetime.strptime(entry.name, "%Y-%m-%d_%H%M%S").replace(tzinfo=BEIJING)
            if entry_dt < cutoff:
                shutil.rmtree(entry)
                deleted[kind] += 1
    return deleted


def _remove_path(path: Path) -> None:
    if path.is_symlink() or path.is_file():
        path.unlink()
    elif path.exists():
        shutil.rmtree(path)


def _rollback_restore(
    target_dir: Path,
    rollback_dir: Path | None,
    installed_names: list[str],
    moved_names: list[str],
) -> list[str]:
    errors: list[str] = []
    for name in reversed(installed_names):
        try:
            _remove_path(target_dir / name)
        except Exception as exc:
            errors.append(f"could not remove new {name}: {exc}")
            return errors
    if rollback_dir is not None:
        for name in reversed(moved_names):
            previous_path = rollback_dir / name
            try:
                os.replace(previous_path, target_dir / name)
            except Exception as exc:
                errors.append(f"could not restore previous {name}: {exc}")
    return errors


def restore_backup(
    backup_dir: Path,
    target_data_dir: Path,
    *,
    force: bool = False,
) -> RestoreResult:
    requested_backup = backup_dir.expanduser()
    if _is_link_or_junction(requested_backup):
        raise BackupError("Backup directory must not be a symlink.")
    backup_path = requested_backup.resolve()

    requested_target = target_data_dir.expanduser()
    if _is_link_or_junction(requested_target):
        raise BackupError("Restore target must not be a symlink.")
    target_path = requested_target.resolve()
    if target_path.parent == target_path:
        raise BackupError("A filesystem root cannot be a restore target.")
    uploads_target = target_path / "uploads"
    if (
        target_path == backup_path
        or backup_path in target_path.parents
        or backup_path == uploads_target
        or uploads_target in backup_path.parents
    ):
        raise BackupError("Restore target and backup directory must not overlap.")

    manifest = validate_backup(backup_path)
    kind: Literal["db", "full"] = manifest["kind"]
    expected_uploads_count = manifest.get("uploads_file_count", 0)

    existing_names: list[str] = []
    db_target = target_path / DATABASE_FILENAME
    if db_target.exists() or db_target.is_symlink():
        existing_names.append(DATABASE_FILENAME)
    for suffix in SQLITE_SIDECARS:
        sidecar = target_path / f"{DATABASE_FILENAME}{suffix}"
        if sidecar.exists() or sidecar.is_symlink():
            existing_names.append(sidecar.name)
    if kind == "full":
        uploads_target = target_path / "uploads"
        if uploads_target.exists() or uploads_target.is_symlink():
            existing_names.append("uploads")

    if existing_names and not force:
        raise BackupError(
            "Restore target already contains existing data; pass force=True (--force) to overwrite."
        )
    for name in existing_names:
        if _is_link_or_junction(target_path / name):
            raise BackupError(f"Restore target {name} must not be a symlink.")

    target_path.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = Path(
        tempfile.mkdtemp(prefix=f".{target_path.name}.restore-", suffix=".tmp", dir=target_path.parent)
    )
    rollback_dir: Path | None = None
    moved_names: list[str] = []
    installed_names: list[str] = []
    target_created = False

    try:
        staged_db = staging_dir / DATABASE_FILENAME
        shutil.copyfile(backup_path / DATABASE_FILENAME, staged_db)
        check_sqlite_integrity(staged_db)

        staged_uploads: Path | None = None
        if kind == "full":
            extracted = _process_upload_archive(
                backup_path / UPLOADS_ARCHIVE,
                extraction_directory=staging_dir,
            )
            if extracted != expected_uploads_count:
                raise BackupError("Restored uploads file count mismatch.")
            staged_uploads = staging_dir / "uploads"

        if not target_path.exists():
            target_path.mkdir()
            target_created = True

        if existing_names:
            rollback_dir = Path(
                tempfile.mkdtemp(
                    prefix=f".{target_path.name}.rollback-",
                    suffix=".tmp",
                    dir=target_path.parent,
                )
            )
            for name in existing_names:
                os.replace(target_path / name, rollback_dir / name)
                moved_names.append(name)

        os.replace(staged_db, db_target)
        installed_names.append(DATABASE_FILENAME)
        if staged_uploads is not None:
            os.replace(staged_uploads, target_path / "uploads")
            installed_names.append("uploads")

        check_sqlite_integrity(db_target)
        restored_uploads_count = 0
        if kind == "full":
            restored_uploads_count = sum(
                1 for _p, _n, is_dir in _walk_uploads(target_path / "uploads") if not is_dir
            )
            if restored_uploads_count != expected_uploads_count:
                raise BackupError("Installed uploads file count does not match manifest.")

    except Exception as exc:
        rollback_errors = _rollback_restore(target_path, rollback_dir, installed_names, moved_names)
        if not rollback_errors:
            for directory in (rollback_dir, staging_dir):
                if directory is not None:
                    shutil.rmtree(directory, ignore_errors=True)
            if target_created:
                try:
                    target_path.rmdir()
                except OSError:
                    pass
        if isinstance(exc, BackupError):
            raise
        raise BackupError(f"Restore failed: {exc}") from exc

    for directory in (rollback_dir, staging_dir):
        if directory is not None:
            shutil.rmtree(directory, ignore_errors=True)
    return RestoreResult(
        target_dir=target_path,
        kind=kind,
        database_integrity="ok",
        uploads_file_count=restored_uploads_count,
    )


def _has_backup_for_day(backups_dir: Path, kind: Literal["db", "full"], day_prefix: str) -> bool:
    kind_dir = backups_dir / kind
    if not kind_dir.is_dir():
        return False
    return any(
        entry.is_dir()
        and not _is_link_or_junction(entry)
        and BACKUP_DIR_PATTERN.fullmatch(entry.name)
        and entry.name.startswith(day_prefix)
        for entry in kind_dir.iterdir()
    )


def run_scheduled_maintenance_once(
    settings: Settings,
    session_factory: sessionmaker,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Run due daily DB backup, orphan image cleanup, weekly full backup, and pruning."""
    local_now = _beijing_time(now)
    day_prefix = f"{local_now.strftime('%Y-%m-%d')}_"
    result: dict[str, Any] = {
        "db_backup": None,
        "full_backup": None,
        "pruned": {"db": 0, "full": 0},
        "orphans_deleted": 0,
    }

    if (local_now.hour, local_now.minute) >= (
        settings.backup_daily_hour,
        settings.backup_daily_minute,
    ) and not _has_backup_for_day(settings.backups_dir, "db", day_prefix):
        db_res = create_db_backup(
            settings.backups_dir,
            database_url=settings.database_url,
            created_at=local_now,
        )
        result["db_backup"] = str(db_res.backup_dir)
        with session_factory() as db:
            result["orphans_deleted"] = cleanup_orphan_images(db, settings.uploads_dir)
        pruned = prune_backups(
            settings.backups_dir,
            db_retention_days=settings.backup_db_retention_days,
            full_retention_weeks=settings.backup_full_retention_weeks,
            now=local_now,
        )
        result["pruned"]["db"] += pruned["db"]
        result["pruned"]["full"] += pruned["full"]

    if (
        local_now.weekday() == settings.backup_weekly_weekday
        and (local_now.hour, local_now.minute)
        >= (settings.backup_weekly_hour, settings.backup_weekly_minute)
        and not _has_backup_for_day(settings.backups_dir, "full", day_prefix)
    ):
        full_res = create_full_backup(
            settings.backups_dir,
            database_url=settings.database_url,
            uploads_dir=settings.uploads_dir,
            created_at=local_now,
        )
        result["full_backup"] = str(full_res.backup_dir)
        pruned = prune_backups(
            settings.backups_dir,
            db_retention_days=settings.backup_db_retention_days,
            full_retention_weeks=settings.backup_full_retention_weeks,
            now=local_now,
        )
        result["pruned"]["db"] += pruned["db"]
        result["pruned"]["full"] += pruned["full"]

    return result

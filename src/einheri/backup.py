from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import tempfile
import zipfile
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from einheri.config import Settings
from einheri.paths import default_paths
from einheri.storage.database import CURRENT_SCHEMA_VERSION, connect, initialize, schema_status
from einheri.version import get_version

BACKUP_FORMAT_VERSION = 1
DATABASE_MEMBER = "einheri.db"
METADATA_MEMBER = "metadata.json"


class BackupError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class BackupRecord:
    path: Path
    metadata: dict[str, Any]


def default_backup_dir() -> Path:
    return default_paths().data_dir / "backups"


def create_backup(settings: Settings, destination: Path | None = None) -> BackupRecord:
    database_path = settings.storage.database_path
    initialize(database_path)
    backup_dir = destination if destination and destination.suffix == "" else default_backup_dir()
    backup_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    created = datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    safe_stamp = created.replace(":", "").replace("-", "")
    target = (
        destination
        if destination and destination.suffix
        else backup_dir / f"einheri-backup-{safe_stamp}.zip"
    )
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="einheri-backup-") as tmpdir:
        db_copy = Path(tmpdir) / DATABASE_MEMBER
        with connect(database_path) as source, sqlite3.connect(db_copy) as dest:
            source.backup(dest)
        db_bytes = db_copy.read_bytes()
        metadata = {
            "backup_format_version": BACKUP_FORMAT_VERSION,
            "created_at": created,
            "einheri_version": get_version(),
            "schema_version": schema_status(db_copy)["schema_version"],
            "supported_schema_version": CURRENT_SCHEMA_VERSION,
            "database_size_bytes": len(db_bytes),
            "database_sha256": hashlib.sha256(db_bytes).hexdigest(),
            "source_database": database_path.name,
            **_conversation_counts(db_copy),
        }
        with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(METADATA_MEMBER, json.dumps(metadata, indent=2, sort_keys=True))
            archive.write(db_copy, DATABASE_MEMBER)
    os.chmod(target, 0o600)
    return BackupRecord(path=target, metadata=metadata)


def list_backups(directory: Path | None = None) -> list[BackupRecord]:
    root = directory or default_backup_dir()
    if not root.exists():
        return []
    records = []
    for path in sorted(root.glob("*.zip")):
        try:
            records.append(BackupRecord(path=path, metadata=inspect_backup(path)))
        except BackupError:
            continue
    return records


def inspect_backup(path: Path) -> dict[str, Any]:
    with zipfile.ZipFile(path) as archive:
        names = set(archive.namelist())
        if {DATABASE_MEMBER, METADATA_MEMBER} - names:
            raise BackupError("BACKUP_INVALID", "Backup is missing required members.")
        metadata = json.loads(archive.read(METADATA_MEMBER))
        db_bytes = archive.read(DATABASE_MEMBER)
    _validate_metadata(metadata, db_bytes)
    return metadata


def restore_backup(settings: Settings, backup_path: Path, *, force: bool = False) -> dict[str, Any]:
    if not force:
        raise BackupError("RESTORE_CONFIRMATION_REQUIRED", "Restore requires --yes.")
    metadata = inspect_backup(backup_path)
    if int(metadata["schema_version"]) > CURRENT_SCHEMA_VERSION:
        raise BackupError("RESTORE_SCHEMA_TOO_NEW", "Backup schema is newer than this binary.")
    database_path = settings.storage.database_path
    database_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.TemporaryDirectory(prefix="einheri-restore-") as tmpdir:
        tmpdir_path = Path(tmpdir)
        candidate = tmpdir_path / DATABASE_MEMBER
        with zipfile.ZipFile(backup_path) as archive:
            candidate.write_bytes(archive.read(DATABASE_MEMBER))
        initialize(candidate)
        if database_path.exists():
            preserved = database_path.with_name(
                f"{database_path.name}.pre-restore-{_restore_stamp()}"
            )
            database_path.replace(preserved)
        else:
            preserved = None
        try:
            os.replace(candidate, database_path)
        except Exception:
            if preserved and preserved.exists() and not database_path.exists():
                preserved.replace(database_path)
            raise
    return {
        "restored": True,
        "backup": str(backup_path),
        "preserved_previous": str(preserved) if preserved else None,
    }


def _validate_metadata(metadata: dict[str, Any], db_bytes: bytes) -> None:
    if metadata.get("backup_format_version") != BACKUP_FORMAT_VERSION:
        raise BackupError("BACKUP_FORMAT_UNSUPPORTED", "Unsupported backup format.")
    expected = metadata.get("database_sha256")
    actual = hashlib.sha256(db_bytes).hexdigest()
    if not expected or expected != actual:
        raise BackupError("BACKUP_CHECKSUM_MISMATCH", "Backup checksum does not match.")
    if int(metadata.get("schema_version", -1)) < 0:
        raise BackupError("BACKUP_SCHEMA_INVALID", "Backup schema metadata is invalid.")


def _conversation_counts(database: Path) -> dict[str, int]:
    """Record how much conversation text a backup carries (counts only, never text)."""
    with closing(connect(database)) as connection:
        try:
            row = connection.execute(
                """
                SELECT (SELECT COUNT(*) FROM conversations) AS conversations,
                       (SELECT COUNT(*) FROM conversation_messages) AS messages
                """
            ).fetchone()
        except sqlite3.OperationalError:
            return {}
    return {
        "conversation_count": int(row["conversations"]),
        "conversation_message_count": int(row["messages"]),
    }


def _restore_stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")

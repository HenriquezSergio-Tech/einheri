from __future__ import annotations

import json
import sqlite3
import tomllib
import zipfile
from pathlib import Path

import pytest

from einheri.backup import BackupError, create_backup, inspect_backup, restore_backup
from einheri.config import Settings
from einheri.release import build_sbom, write_checksums, write_release_manifest
from einheri.storage.database import (
    CURRENT_SCHEMA_VERSION,
    DatabaseSchemaError,
    Migration,
    apply_migrations,
    connect,
    initialize,
    schema_status,
)
from einheri.storage.knowledge import KnowledgeRepository
from einheri.systemd import render_user_unit


def test_license_and_contribution_governance_files_are_explicit():
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))
    license_text = Path("LICENSE").read_text(encoding="utf-8")
    contributing = Path("CONTRIBUTING.md").read_text(encoding="utf-8")

    assert pyproject["project"]["license"] == "MIT"
    assert pyproject["project"]["license-files"] == ["LICENSE"]
    assert "MIT License" in license_text
    assert "Copyright (c) 2026 Serge728" in license_text
    assert "Developer Certificate of Origin 1.1" in contributing
    assert "git commit -s" in contributing
    assert "No Contributor License Agreement is required" in contributing
    assert "MODEL PROPOSES" in contributing


def test_schema_version_initializes_and_is_idempotent(tmp_path: Path):
    database = tmp_path / "einheri.db"

    initialize(database)
    initialize(database)
    status = schema_status(database)

    assert status["schema_version"] == CURRENT_SCHEMA_VERSION
    assert status["status"] == "current"
    assert [item["version"] for item in status["applied"]] == [1, 2]


def test_future_schema_is_rejected(tmp_path: Path):
    database = tmp_path / "future.db"
    initialize(database)
    with connect(database) as connection:
        connection.execute(
            """
            INSERT INTO einheri_metadata (key, value, updated_at)
            VALUES ('schema_version', '999', datetime('now'))
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """
        )

    with pytest.raises(DatabaseSchemaError) as exc_info:
        initialize(database)

    assert exc_info.value.code == "DATABASE_SCHEMA_TOO_NEW"


def test_failed_migration_does_not_mark_applied(tmp_path: Path):
    database = tmp_path / "failure.db"

    def migration_one(connection: sqlite3.Connection) -> None:
        connection.execute("CREATE TABLE kept (id text PRIMARY KEY)")

    def migration_two(_connection: sqlite3.Connection) -> None:
        raise RuntimeError("boom")

    with connect(database) as connection:
        with pytest.raises(RuntimeError):
            apply_migrations(
                connection,
                (
                    Migration(1, "kept", migration_one),
                    Migration(2, "boom", migration_two),
                ),
                supported_version=2,
            )
        rows = connection.execute(
            "SELECT version FROM einheri_schema_migrations ORDER BY version"
        ).fetchall()
        version = connection.execute(
            "SELECT value FROM einheri_metadata WHERE key = 'schema_version'"
        ).fetchone()

    assert [row["version"] for row in rows] == [1]
    assert version["value"] == "1"


def test_backup_restore_preserves_application_database_state(tmp_path: Path):
    database = tmp_path / "einheri.db"
    settings = Settings(storage={"database_path": database})
    KnowledgeRepository(database).create_collection("docs", "backup test")

    record = create_backup(settings, tmp_path / "backups")
    database.unlink()
    restore = restore_backup(settings, record.path, force=True)
    restored = KnowledgeRepository(database).get_collection("docs")

    assert record.path.exists()
    assert inspect_backup(record.path)["schema_version"] == CURRENT_SCHEMA_VERSION
    assert restore["restored"] is True
    assert restored is not None
    assert restored.description == "backup test"


def test_backup_rejects_checksum_mismatch(tmp_path: Path):
    database = tmp_path / "einheri.db"
    settings = Settings(storage={"database_path": database})
    initialize(database)
    record = create_backup(settings, tmp_path / "backups")
    corrupt = tmp_path / "corrupt.zip"

    with zipfile.ZipFile(record.path) as source:
        metadata = json.loads(source.read("metadata.json"))
        db_bytes = source.read("einheri.db") + b"corrupt"
    with zipfile.ZipFile(corrupt, "w") as archive:
        archive.writestr("metadata.json", json.dumps(metadata))
        archive.writestr("einheri.db", db_bytes)

    with pytest.raises(BackupError) as exc_info:
        inspect_backup(corrupt)

    assert exc_info.value.code == "BACKUP_CHECKSUM_MISMATCH"


def test_restore_requires_confirmation(tmp_path: Path):
    database = tmp_path / "einheri.db"
    settings = Settings(storage={"database_path": database})
    initialize(database)
    record = create_backup(settings, tmp_path / "backups")

    with pytest.raises(BackupError) as exc_info:
        restore_backup(settings, record.path)

    assert exc_info.value.code == "RESTORE_CONFIRMATION_REQUIRED"


def test_systemd_user_unit_uses_installed_entrypoint_without_source_paths():
    unit = render_user_unit()

    assert "ExecStart=%h/.local/bin/ein serve --host 127.0.0.1 --port 8090" in unit
    assert "uv run" not in unit
    assert "/home/" not in unit
    assert "WorkingDirectory" not in unit


def test_release_metadata_outputs_standard_artifacts_without_local_paths(tmp_path: Path):
    dist = tmp_path / "dist"
    dist.mkdir()
    (dist / "einheri-0.1.0-py3-none-any.whl").write_bytes(b"wheel")
    (dist / "einheri-0.1.0.tar.gz").write_bytes(b"sdist")

    sbom = build_sbom(dist)
    checksums = write_checksums(dist)
    manifest = write_release_manifest(dist, commit="abc123", dirty=True)

    manifest_data = json.loads(manifest.read_text(encoding="utf-8"))
    sbom_data = json.loads(sbom.read_text(encoding="utf-8"))
    combined = checksums.read_text(encoding="utf-8") + sbom.read_text(encoding="utf-8")
    combined += manifest.read_text(encoding="utf-8")

    assert checksums.exists()
    assert "einheri-sbom.cdx.json" in checksums.read_text(encoding="utf-8")
    assert sbom_data["bomFormat"] == "CycloneDX"
    assert {item["name"] for item in sbom_data["components"]}.isdisjoint({"pytest", "ruff"})
    assert manifest_data["schema_version"] == CURRENT_SCHEMA_VERSION
    assert manifest_data["dirty"] is True
    assert "/home/" not in combined
    assert "Valhalla" not in combined


def test_sbom_lists_the_npm_packages_bundled_into_the_webui(tmp_path):
    static = tmp_path / "static"
    static.mkdir()
    (static / "THIRD_PARTY_LICENSES.md").write_text(
        "# Licenses\n\n## dompurify - 3.5.1 ((MPL-2.0 OR Apache-2.0))\n\nApache...\n"
        "## preact - 11.3.0 (MIT)\n\nMIT...\n",
        encoding="utf-8",
    )
    dist = tmp_path / "dist"
    dist.mkdir()
    sbom = json.loads(build_sbom(dist, webui_static=static).read_text(encoding="utf-8"))
    npm = [item for item in sbom["components"] if item["purl"].startswith("pkg:npm/")]
    assert [(item["name"], item["version"]) for item in npm] == [
        ("dompurify", "3.5.1"),
        ("preact", "11.3.0"),
    ]
    assert npm[0]["licenses"] == [{"expression": "MPL-2.0 OR Apache-2.0"}]
    assert npm[0]["properties"] == [{"name": "einheri:bundled-in", "value": "einheri/webui/static"}]

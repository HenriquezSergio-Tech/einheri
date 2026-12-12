# Migrations

Einheri stores explicit SQLite schema state in `einheri_metadata` and
`einheri_schema_migrations`.

The current schema version is `2`. Migrations are deterministic, ordered by integer
version, and recorded only after the migration body succeeds. Re-running startup or
`ein migrate apply` is idempotent.

| Version | Name | Adds |
| --- | --- | --- |
| 1 | `initial-schema` | Telemetry, budgets, knowledge, workspaces, tools, approvals, MCP state |
| 2 | `conversations` | `conversations` and `conversation_messages` (Phase 8A) |

Migration 2 only creates tables. Einheri 0.1.1 and earlier refuse a version 2 database
with `DATABASE_SCHEMA_TOO_NEW`. To downgrade, restore a backup taken before the upgrade.

Older binaries refuse databases whose recorded schema version is newer than the binary's
supported version with `DATABASE_SCHEMA_TOO_NEW`. There is no destructive fallback.

Rollback is backup-based in Phase 6E. Migration records include a rollback class; current
schema creation is `BACKUP_REQUIRED`.

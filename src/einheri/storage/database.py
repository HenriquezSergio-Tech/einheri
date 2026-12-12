from __future__ import annotations

import sqlite3
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

CURRENT_SCHEMA_VERSION = 2


class DatabaseSchemaError(RuntimeError):
    def __init__(self, code: str, message: str, details: dict | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details or {}


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    apply: Callable[[sqlite3.Connection], None]
    rollback: str = "BACKUP_REQUIRED"


SCHEMA = """
CREATE TABLE IF NOT EXISTS inference_requests (
  request_id text PRIMARY KEY,
  created_at text NOT NULL,
  profile text NOT NULL,
  task_type text,
  selected_alias text NOT NULL,
  provider text NOT NULL,
  model text NOT NULL,
  complexity_score integer NOT NULL,
  route_reason text NOT NULL,
  forced_model text,
  status text NOT NULL,
  prompt_chars integer NOT NULL,
  message_count integer NOT NULL,
  prompt_tokens integer,
  completion_tokens integer,
  total_tokens integer,
  provider_latency_ms integer,
  total_latency_ms integer,
  error_code text,
  error_message text,
  metadata_json text,
  prompt_content text,
  response_content text
);

CREATE INDEX IF NOT EXISTS idx_inference_requests_created_at
ON inference_requests(created_at DESC);

CREATE TABLE IF NOT EXISTS ai_attempts (
  attempt_id text PRIMARY KEY,
  request_id text NOT NULL,
  sequence integer NOT NULL,
  created_at text NOT NULL,
  execution_mode text NOT NULL,
  route_trigger text,
  provider text NOT NULL,
  model_alias text NOT NULL,
  provider_model text,
  is_cloud integer NOT NULL,
  status text NOT NULL,
  prompt_tokens integer,
  completion_tokens integer,
  total_tokens integer,
  estimated_cost_usd real,
  provider_reported_cost_usd real,
  actual_cost_usd real,
  reserved_cost_usd real,
  budget_mode text,
  reservation_basis text,
  budget_signal text,
  provider_request_id text,
  latency_ms integer,
  error_code text
);

CREATE INDEX IF NOT EXISTS idx_ai_attempts_request_id
ON ai_attempts(request_id, sequence);

CREATE TABLE IF NOT EXISTS cloud_budget_reservations (
  reservation_id text PRIMARY KEY,
  request_id text NOT NULL,
  created_at text NOT NULL,
  utc_day text NOT NULL,
  model_alias text NOT NULL,
  amount_usd real NOT NULL,
  status text NOT NULL,
  settled_amount_usd real NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_cloud_budget_reservations_day
ON cloud_budget_reservations(utc_day, status);

CREATE TABLE IF NOT EXISTS cloud_budget_ledger (
  entry_id text PRIMARY KEY,
  request_id text NOT NULL,
  attempt_id text,
  reservation_id text,
  created_at text NOT NULL,
  utc_day text NOT NULL,
  entry_type text NOT NULL,
  amount_usd real NOT NULL,
  model_alias text,
  status text NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_cloud_budget_ledger_day
ON cloud_budget_ledger(utc_day, created_at DESC);

CREATE TABLE IF NOT EXISTS knowledge_collections (
  collection_id text PRIMARY KEY,
  name text NOT NULL UNIQUE,
  description text,
  created_at text NOT NULL,
  updated_at text NOT NULL
);

CREATE TABLE IF NOT EXISTS knowledge_sources (
  source_id text PRIMARY KEY,
  collection_id text NOT NULL,
  source_type text NOT NULL,
  canonical_uri text NOT NULL,
  display_name text NOT NULL,
  content_hash text,
  indexed_at text,
  metadata_json text NOT NULL DEFAULT '{}',
  missing integer NOT NULL DEFAULT 0,
  FOREIGN KEY(collection_id) REFERENCES knowledge_collections(collection_id) ON DELETE CASCADE,
  UNIQUE(collection_id, canonical_uri)
);

CREATE TABLE IF NOT EXISTS knowledge_documents (
  document_id text PRIMARY KEY,
  source_id text NOT NULL,
  collection_id text NOT NULL,
  media_type text NOT NULL,
  language text,
  content_hash text NOT NULL,
  size_bytes integer NOT NULL,
  indexed_at text NOT NULL,
  FOREIGN KEY(source_id) REFERENCES knowledge_sources(source_id) ON DELETE CASCADE,
  FOREIGN KEY(collection_id) REFERENCES knowledge_collections(collection_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_knowledge_documents_collection
ON knowledge_documents(collection_id);

CREATE TABLE IF NOT EXISTS knowledge_chunks (
  chunk_id text PRIMARY KEY,
  document_id text NOT NULL,
  collection_id text NOT NULL,
  source_id text NOT NULL,
  ordinal integer NOT NULL,
  text text NOT NULL,
  text_hash text NOT NULL,
  start_line integer,
  end_line integer,
  char_count integer NOT NULL,
  embedding_model text NOT NULL,
  embedding_dimension integer NOT NULL,
  embedding_json text NOT NULL,
  created_at text NOT NULL,
  FOREIGN KEY(document_id) REFERENCES knowledge_documents(document_id) ON DELETE CASCADE,
  FOREIGN KEY(collection_id) REFERENCES knowledge_collections(collection_id) ON DELETE CASCADE,
  FOREIGN KEY(source_id) REFERENCES knowledge_sources(source_id) ON DELETE CASCADE,
  UNIQUE(document_id, ordinal)
);

CREATE INDEX IF NOT EXISTS idx_knowledge_chunks_collection
ON knowledge_chunks(collection_id);

CREATE TABLE IF NOT EXISTS knowledge_operations (
  operation_id text PRIMARY KEY,
  collection_id text,
  operation_type text NOT NULL,
  created_at text NOT NULL,
  duration_ms integer NOT NULL,
  metadata_json text NOT NULL DEFAULT '{}',
  FOREIGN KEY(collection_id) REFERENCES knowledge_collections(collection_id) ON DELETE SET NULL
);

CREATE TABLE IF NOT EXISTS ai_workspaces (
  workspace_id text PRIMARY KEY,
  name text NOT NULL UNIQUE,
  canonical_root text NOT NULL UNIQUE,
  collection_id text NOT NULL,
  created_at text NOT NULL,
  updated_at text NOT NULL,
  last_indexed_at text,
  last_completed_index_run_id text,
  metadata_json text NOT NULL DEFAULT '{}',
  FOREIGN KEY(collection_id) REFERENCES knowledge_collections(collection_id) ON DELETE RESTRICT
);

CREATE TABLE IF NOT EXISTS ai_workspace_index_runs (
  run_id text PRIMARY KEY,
  workspace_id text NOT NULL,
  started_at text NOT NULL,
  finished_at text,
  status text NOT NULL,
  files_discovered integer NOT NULL DEFAULT 0,
  files_processed integer NOT NULL DEFAULT 0,
  files_unchanged integer NOT NULL DEFAULT 0,
  files_changed integer NOT NULL DEFAULT 0,
  files_skipped integer NOT NULL DEFAULT 0,
  documents_indexed integer NOT NULL DEFAULT 0,
  documents_deleted integer NOT NULL DEFAULT 0,
  chunks_created integer NOT NULL DEFAULT 0,
  embedding_batches integer NOT NULL DEFAULT 0,
  error_code text,
  error_summary text,
  metadata_json text NOT NULL DEFAULT '{}',
  created_at text NOT NULL,
  updated_at text NOT NULL,
  FOREIGN KEY(workspace_id) REFERENCES ai_workspaces(workspace_id) ON DELETE CASCADE
);

CREATE INDEX IF NOT EXISTS idx_ai_workspace_index_runs_workspace
ON ai_workspace_index_runs(workspace_id, started_at DESC);

CREATE TABLE IF NOT EXISTS tool_executions (
  tool_execution_id text PRIMARY KEY,
  request_id text NOT NULL,
  tool_call_id text NOT NULL,
  tool_name text NOT NULL,
  workspace_id text,
  risk text NOT NULL,
  status text NOT NULL,
  started_at text NOT NULL,
  finished_at text,
  duration_ms integer,
  approval_required integer NOT NULL,
  approval_state text NOT NULL,
  error_code text,
  input_metadata_json text NOT NULL DEFAULT '{}',
  result_metadata_json text NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_tool_executions_request
ON tool_executions(request_id, started_at DESC);

CREATE TABLE IF NOT EXISTS tool_approvals (
  approval_id text PRIMARY KEY,
  request_id text NOT NULL,
  tool_call_id text NOT NULL,
  workspace_id text,
  tool_name text NOT NULL,
  risk text NOT NULL,
  invocation_hash text NOT NULL,
  preview_hash text NOT NULL,
  precondition_hash text NOT NULL,
  state text NOT NULL,
  created_at text NOT NULL,
  expires_at text NOT NULL,
  decided_at text,
  consumed_at text,
  metadata_json text NOT NULL DEFAULT '{}'
);

CREATE INDEX IF NOT EXISTS idx_tool_approvals_state
ON tool_approvals(state, expires_at);

CREATE TABLE IF NOT EXISTS mcp_servers (
  server_id text PRIMARY KEY,
  name text NOT NULL UNIQUE,
  transport text NOT NULL,
  enabled integer NOT NULL DEFAULT 0,
  command text NOT NULL,
  args_json text NOT NULL DEFAULT '[]',
  cwd text,
  startup_timeout_seconds real NOT NULL,
  call_timeout_seconds real NOT NULL,
  created_at text NOT NULL,
  updated_at text NOT NULL
);

CREATE TABLE IF NOT EXISTS mcp_discovered_tools (
  server_id text NOT NULL,
  remote_name text NOT NULL,
  description text NOT NULL DEFAULT '',
  input_schema_json text NOT NULL DEFAULT '{}',
  schema_hash text NOT NULL,
  last_seen_at text NOT NULL,
  PRIMARY KEY(server_id, remote_name),
  FOREIGN KEY(server_id) REFERENCES mcp_servers(server_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS mcp_tool_policies (
  server_id text NOT NULL,
  remote_name text NOT NULL,
  enabled integer NOT NULL DEFAULT 0,
  risk text NOT NULL,
  workspace_required integer NOT NULL DEFAULT 0,
  approved_schema_hash text NOT NULL,
  created_at text NOT NULL,
  updated_at text NOT NULL,
  PRIMARY KEY(server_id, remote_name),
  FOREIGN KEY(server_id) REFERENCES mcp_servers(server_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS mcp_server_exports (
  tool_name text PRIMARY KEY,
  enabled integer NOT NULL DEFAULT 1,
  created_at text NOT NULL,
  updated_at text NOT NULL
);

CREATE TABLE IF NOT EXISTS mcp_server_principals (
  principal_id text PRIMARY KEY,
  alias text NOT NULL UNIQUE,
  issuer text NOT NULL,
  client_id text NOT NULL,
  match_mode text NOT NULL,
  subject_hash text,
  enabled integer NOT NULL DEFAULT 1,
  created_at text NOT NULL,
  updated_at text NOT NULL,
  UNIQUE(issuer, client_id, match_mode, subject_hash)
);

CREATE TABLE IF NOT EXISTS mcp_server_grants (
  grant_id text PRIMARY KEY,
  principal_id text NOT NULL,
  tool_name text NOT NULL,
  enabled integer NOT NULL DEFAULT 1,
  approved_schema_hash text NOT NULL,
  expires_at text,
  created_at text NOT NULL,
  updated_at text NOT NULL,
  UNIQUE(principal_id, tool_name),
  FOREIGN KEY(principal_id) REFERENCES mcp_server_principals(principal_id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS mcp_env_refs (
  server_id text NOT NULL,
  child_name text NOT NULL,
  host_source_name text NOT NULL,
  created_at text NOT NULL,
  updated_at text NOT NULL,
  PRIMARY KEY(server_id, child_name),
  FOREIGN KEY(server_id) REFERENCES mcp_servers(server_id) ON DELETE CASCADE
);
"""


def _migration_001_initial_schema(connection: sqlite3.Connection) -> None:
    connection.executescript(SCHEMA)
    _legacy_column_migrations(connection)
    _initialize_fts(connection)


CONVERSATIONS_SCHEMA = """
CREATE TABLE IF NOT EXISTS conversations (
  conversation_id text PRIMARY KEY,
  title text NOT NULL,
  created_at text NOT NULL,
  updated_at text NOT NULL,
  workspace_id text,
  model_alias text,
  pinned integer NOT NULL DEFAULT 0,
  archived integer NOT NULL DEFAULT 0,
  active_leaf_id text,
  FOREIGN KEY(workspace_id) REFERENCES ai_workspaces(workspace_id) ON DELETE SET NULL
);

CREATE INDEX IF NOT EXISTS idx_conversations_listing
ON conversations(archived, pinned DESC, updated_at DESC, conversation_id DESC);

CREATE TABLE IF NOT EXISTS conversation_messages (
  message_id text PRIMARY KEY,
  conversation_id text NOT NULL,
  parent_id text,
  seq integer NOT NULL,
  role text NOT NULL CHECK (role IN ('user', 'assistant')),
  content text NOT NULL,
  status text NOT NULL CHECK (status IN ('complete', 'cancelled', 'error')),
  model_alias text,
  request_id text,
  prompt_tokens integer,
  completion_tokens integer,
  error_code text,
  citations_json text NOT NULL DEFAULT '[]',
  tool_call_ids_json text NOT NULL DEFAULT '[]',
  created_at text NOT NULL,
  FOREIGN KEY(conversation_id) REFERENCES conversations(conversation_id) ON DELETE CASCADE,
  FOREIGN KEY(parent_id) REFERENCES conversation_messages(message_id) ON DELETE CASCADE,
  UNIQUE(conversation_id, seq)
);

CREATE INDEX IF NOT EXISTS idx_conversation_messages_parent
ON conversation_messages(conversation_id, parent_id, seq);
"""


def _migration_002_conversations(connection: sqlite3.Connection) -> None:
    connection.executescript(CONVERSATIONS_SCHEMA)


MIGRATIONS: tuple[Migration, ...] = (
    Migration(1, "initial-schema", _migration_001_initial_schema, rollback="BACKUP_REQUIRED"),
    Migration(2, "conversations", _migration_002_conversations, rollback="BACKUP_REQUIRED"),
)


def connect(database_path: Path) -> sqlite3.Connection:
    database_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(database_path)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def initialize(database_path: Path) -> None:
    with connect(database_path) as connection:
        apply_migrations(connection)


def apply_migrations(
    connection: sqlite3.Connection,
    migrations: tuple[Migration, ...] = MIGRATIONS,
    *,
    supported_version: int = CURRENT_SCHEMA_VERSION,
) -> None:
    _ensure_migration_tables(connection)
    current = _schema_version(connection)
    if current > supported_version:
        raise DatabaseSchemaError(
            "DATABASE_SCHEMA_TOO_NEW",
            "Database schema is newer than this Einheri binary supports.",
            {
                "database_schema": current,
                "supported_schema": supported_version,
            },
        )
    for migration in sorted(migrations, key=lambda item: item.version):
        if migration.version <= current:
            continue
        if migration.version > supported_version:
            break
        with connection:
            migration.apply(connection)
            connection.execute(
                """
                INSERT INTO einheri_schema_migrations (version, name, applied_at, rollback)
                VALUES (?, ?, datetime('now'), ?)
                """,
                (migration.version, migration.name, migration.rollback),
            )
            _set_schema_version(connection, migration.version)
        current = migration.version
    _initialize_fts(connection)


def apply_migrations_to_path(database_path: Path) -> None:
    with connect(database_path) as connection:
        apply_migrations(connection)


def schema_status(database_path: Path) -> dict:
    with connect(database_path) as connection:
        _ensure_migration_tables(connection)
        version = _schema_version(connection)
        if version > CURRENT_SCHEMA_VERSION:
            return {
                "schema_version": version,
                "supported_schema_version": CURRENT_SCHEMA_VERSION,
                "status": "too_new",
                "pending": [],
                "applied": _applied_migrations(connection),
            }
        pending = [
            {"version": migration.version, "name": migration.name, "rollback": migration.rollback}
            for migration in MIGRATIONS
            if migration.version > version
        ]
        return {
            "schema_version": version,
            "supported_schema_version": CURRENT_SCHEMA_VERSION,
            "status": "current" if not pending else "pending",
            "pending": pending,
            "applied": _applied_migrations(connection),
        }


def _ensure_migration_tables(connection: sqlite3.Connection) -> None:
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS einheri_metadata (
          key text PRIMARY KEY,
          value text NOT NULL,
          updated_at text NOT NULL
        )
        """
    )
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS einheri_schema_migrations (
          version integer PRIMARY KEY,
          name text NOT NULL,
          applied_at text NOT NULL,
          rollback text NOT NULL
        )
        """
    )


def _schema_version(connection: sqlite3.Connection) -> int:
    row = connection.execute(
        "SELECT value FROM einheri_metadata WHERE key = 'schema_version'"
    ).fetchone()
    return int(row["value"]) if row else 0


def _set_schema_version(connection: sqlite3.Connection, version: int) -> None:
    connection.execute(
        """
        INSERT INTO einheri_metadata (key, value, updated_at)
        VALUES ('schema_version', ?, datetime('now'))
        ON CONFLICT(key) DO UPDATE SET
          value = excluded.value,
          updated_at = excluded.updated_at
        """,
        (str(version),),
    )


def _applied_migrations(connection: sqlite3.Connection) -> list[dict]:
    rows = connection.execute(
        """
        SELECT version, name, applied_at, rollback
        FROM einheri_schema_migrations
        ORDER BY version
        """
    ).fetchall()
    return [dict(row) for row in rows]


def _legacy_column_migrations(connection: sqlite3.Connection) -> None:
    _add_missing_columns(
        connection,
        "inference_requests",
        {
            "prompt_content": "text",
            "response_content": "text",
        },
    )
    _add_missing_columns(
        connection,
        "knowledge_sources",
        {
            "missing": "integer NOT NULL DEFAULT 0",
        },
    )
    _add_missing_columns(
        connection,
        "ai_attempts",
        {
            "provider_reported_cost_usd": "real",
            "budget_mode": "text",
            "reservation_basis": "text",
            "budget_signal": "text",
        },
    )


def _initialize_fts(connection: sqlite3.Connection) -> None:
    try:
        connection.execute(
            """
            CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_chunks_fts
            USING fts5(chunk_id UNINDEXED, collection_id UNINDEXED, text)
            """
        )
    except sqlite3.Error:
        return


def _add_missing_columns(
    connection: sqlite3.Connection,
    table_name: str,
    columns: dict[str, str],
) -> None:
    existing = {
        row["name"] for row in connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    }
    for column_name, column_type in columns.items():
        if column_name not in existing:
            connection.execute(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {column_type}")


def check_writable(database_path: Path) -> bool:
    try:
        initialize(database_path)
        with connect(database_path) as connection:
            connection.execute("PRAGMA user_version")
        return True
    except (sqlite3.Error, DatabaseSchemaError):
        return False

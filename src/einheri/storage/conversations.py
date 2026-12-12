"""Conversation store: conversations and their message trees.

Message text is user data. It lives only in these tables, never in telemetry or audit
records. Deletes are hard deletes with SQLite secure_delete enabled.
"""

from __future__ import annotations

import base64
import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from einheri.storage.database import apply_migrations, connect, initialize

MESSAGE_ROLES = {"user", "assistant"}
MESSAGE_STATUSES = {"complete", "cancelled", "error"}


class ConversationNotFound(KeyError):
    pass


class MessageNotFound(KeyError):
    pass


@dataclass(frozen=True)
class Conversation:
    conversation_id: str
    title: str
    created_at: str
    updated_at: str
    workspace_id: str | None
    model_alias: str | None
    pinned: bool
    archived: bool
    active_leaf_id: str | None
    message_count: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "conversation_id": self.conversation_id,
            "title": self.title,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "workspace_id": self.workspace_id,
            "model_alias": self.model_alias,
            "pinned": self.pinned,
            "archived": self.archived,
            "active_leaf_id": self.active_leaf_id,
            "message_count": self.message_count,
        }


@dataclass(frozen=True)
class StoredMessage:
    message_id: str
    conversation_id: str
    parent_id: str | None
    seq: int
    role: str
    content: str
    status: str
    model_alias: str | None
    request_id: str | None
    prompt_tokens: int | None
    completion_tokens: int | None
    error_code: str | None
    citations: list[dict[str, Any]]
    tool_call_ids: list[str]
    created_at: str
    sibling_ids: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "message_id": self.message_id,
            "conversation_id": self.conversation_id,
            "parent_id": self.parent_id,
            "role": self.role,
            "content": self.content,
            "status": self.status,
            "model_alias": self.model_alias,
            "request_id": self.request_id,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "error_code": self.error_code,
            "citations": self.citations,
            "tool_call_ids": self.tool_call_ids,
            "created_at": self.created_at,
            "sibling_ids": self.sibling_ids,
        }


class ConversationRepository:
    """SQLite-backed conversation store.

    ``ConversationRepository(path)`` persists to the application database.
    ``ConversationRepository.in_memory()`` keeps everything in one private in-memory
    connection that disappears with the object; it is used when persistence is disabled.
    """

    def __init__(
        self,
        database_path: Path | None = None,
        *,
        connection_factory: Callable[[], sqlite3.Connection] | None = None,
    ) -> None:
        if connection_factory is None:
            if database_path is None:
                raise ValueError("database_path or connection_factory is required")
            initialize(database_path)
            path = database_path

            def factory() -> sqlite3.Connection:
                return connect(path)

            self._factory = factory
            self._owns_connections = True
        else:
            self._factory = connection_factory
            self._owns_connections = False
        self.persistent = database_path is not None

    @classmethod
    def in_memory(cls) -> ConversationRepository:
        connection = sqlite3.connect(":memory:", check_same_thread=False)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        apply_migrations(connection)
        return cls(connection_factory=lambda: connection)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = self._factory()
        try:
            with connection:
                yield connection
        finally:
            if self._owns_connections:
                connection.close()

    # Conversations

    def create(
        self,
        *,
        title: str,
        workspace_id: str | None = None,
        model_alias: str | None = None,
    ) -> Conversation:
        now = _now()
        conversation_id = str(uuid4())
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO conversations (
                  conversation_id, title, created_at, updated_at, workspace_id, model_alias,
                  pinned, archived, active_leaf_id
                )
                VALUES (?, ?, ?, ?, ?, ?, 0, 0, NULL)
                """,
                (conversation_id, title, now, now, workspace_id, model_alias),
            )
        return self.get(conversation_id)

    def get(self, conversation_id: str) -> Conversation:
        with self._connect() as connection:
            row = connection.execute(
                f"{_CONVERSATION_SELECT} WHERE c.conversation_id = ?",
                (conversation_id,),
            ).fetchone()
        if row is None:
            raise ConversationNotFound(conversation_id)
        return _conversation(row)

    def list(
        self,
        *,
        limit: int = 20,
        cursor: str | None = None,
        archived: bool = False,
    ) -> tuple[list[Conversation], str | None]:
        params: list[Any] = [1 if archived else 0]
        where = "c.archived = ?"
        if cursor:
            pinned, updated_at, conversation_id = _decode_cursor(cursor)
            where += (
                " AND (c.pinned < ? OR (c.pinned = ? AND (c.updated_at < ? OR "
                "(c.updated_at = ? AND c.conversation_id < ?))))"
            )
            params.extend([pinned, pinned, updated_at, updated_at, conversation_id])
        params.append(limit + 1)
        with self._connect() as connection:
            rows = connection.execute(
                f"""
                {_CONVERSATION_SELECT}
                WHERE {where}
                ORDER BY c.pinned DESC, c.updated_at DESC, c.conversation_id DESC
                LIMIT ?
                """,
                params,
            ).fetchall()
        items = [_conversation(row) for row in rows[:limit]]
        next_cursor = None
        if len(rows) > limit and items:
            last = items[-1]
            next_cursor = _encode_cursor(
                1 if last.pinned else 0, last.updated_at, last.conversation_id
            )
        return items, next_cursor

    def update(
        self,
        conversation_id: str,
        *,
        title: str | None = None,
        pinned: bool | None = None,
        archived: bool | None = None,
        model_alias: str | None = None,
        clear_model_alias: bool = False,
        active_leaf_id: str | None = None,
    ) -> Conversation:
        assignments: list[str] = []
        params: list[Any] = []
        if title is not None:
            assignments.append("title = ?")
            params.append(title)
        if pinned is not None:
            assignments.append("pinned = ?")
            params.append(1 if pinned else 0)
        if archived is not None:
            assignments.append("archived = ?")
            params.append(1 if archived else 0)
        if model_alias is not None or clear_model_alias:
            assignments.append("model_alias = ?")
            params.append(model_alias)
        with self._connect() as connection:
            self._require_conversation(connection, conversation_id)
            if active_leaf_id is not None:
                self._require_message(connection, conversation_id, active_leaf_id)
                assignments.append("active_leaf_id = ?")
                params.append(active_leaf_id)
            if assignments:
                assignments.append("updated_at = ?")
                params.append(_now())
                params.append(conversation_id)
                connection.execute(
                    f"UPDATE conversations SET {', '.join(assignments)} WHERE conversation_id = ?",
                    params,
                )
        return self.get(conversation_id)

    def delete(self, conversation_id: str) -> None:
        with self._connect() as connection:
            connection.execute("PRAGMA secure_delete = ON")
            cursor = connection.execute(
                "DELETE FROM conversations WHERE conversation_id = ?",
                (conversation_id,),
            )
            if cursor.rowcount == 0:
                raise ConversationNotFound(conversation_id)

    def delete_all(self) -> int:
        with self._connect() as connection:
            connection.execute("PRAGMA secure_delete = ON")
            count = connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            connection.execute("DELETE FROM conversation_messages")
            connection.execute("DELETE FROM conversations")
        return int(count)

    def counts(self) -> dict[str, int]:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT (SELECT COUNT(*) FROM conversations) AS conversations,
                       (SELECT COUNT(*) FROM conversation_messages) AS messages
                """
            ).fetchone()
            conversations, messages = row["conversations"], row["messages"]
        return {"conversations": int(conversations), "messages": int(messages)}

    # Messages

    def add_message(
        self,
        conversation_id: str,
        *,
        parent_id: str | None,
        role: str,
        content: str,
        status: str = "complete",
        model_alias: str | None = None,
        request_id: str | None = None,
        prompt_tokens: int | None = None,
        completion_tokens: int | None = None,
        error_code: str | None = None,
        citations: list[dict[str, Any]] | None = None,
        tool_call_ids: list[str] | None = None,
        set_active_leaf: bool = True,
        title_if_untitled: str | None = None,
    ) -> StoredMessage:
        if role not in MESSAGE_ROLES:
            raise ValueError(f"unsupported message role: {role}")
        if status not in MESSAGE_STATUSES:
            raise ValueError(f"unsupported message status: {status}")
        message_id = str(uuid4())
        now = _now()
        with self._connect() as connection:
            self._require_conversation(connection, conversation_id)
            if parent_id is not None:
                self._require_message(connection, conversation_id, parent_id)
            seq = connection.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 FROM conversation_messages "
                "WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()[0]
            connection.execute(
                """
                INSERT INTO conversation_messages (
                  message_id, conversation_id, parent_id, seq, role, content, status,
                  model_alias, request_id, prompt_tokens, completion_tokens, error_code,
                  citations_json, tool_call_ids_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    message_id,
                    conversation_id,
                    parent_id,
                    seq,
                    role,
                    content,
                    status,
                    model_alias,
                    request_id,
                    prompt_tokens,
                    completion_tokens,
                    error_code,
                    json.dumps(citations or [], sort_keys=True, default=str),
                    json.dumps(tool_call_ids or []),
                    now,
                ),
            )
            assignments = ["updated_at = ?"]
            params: list[Any] = [now]
            if set_active_leaf:
                assignments.append("active_leaf_id = ?")
                params.append(message_id)
            if title_if_untitled:
                assignments.append("title = CASE WHEN title = '' THEN ? ELSE title END")
                params.append(title_if_untitled)
            params.append(conversation_id)
            connection.execute(
                f"UPDATE conversations SET {', '.join(assignments)} WHERE conversation_id = ?",
                params,
            )
        return self.get_message(conversation_id, message_id)

    def get_message(self, conversation_id: str, message_id: str) -> StoredMessage:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM conversation_messages WHERE conversation_id = ? AND message_id = ?",
                (conversation_id, message_id),
            ).fetchone()
            if row is None:
                raise MessageNotFound(message_id)
            siblings = self._sibling_ids(connection, conversation_id, row["parent_id"])
        return _message(row, siblings)

    def branch(self, conversation_id: str, leaf_id: str | None = None) -> list[StoredMessage]:
        """Return the path from the root to ``leaf_id`` (default: the active leaf)."""
        with self._connect() as connection:
            conversation = connection.execute(
                "SELECT active_leaf_id FROM conversations WHERE conversation_id = ?",
                (conversation_id,),
            ).fetchone()
            if conversation is None:
                raise ConversationNotFound(conversation_id)
            current = leaf_id if leaf_id is not None else conversation["active_leaf_id"]
            rows: list[sqlite3.Row] = []
            seen: set[str] = set()
            while current is not None:
                if current in seen:  # pragma: no cover - parent cycles cannot be inserted
                    break
                seen.add(current)
                row = connection.execute(
                    "SELECT * FROM conversation_messages "
                    "WHERE conversation_id = ? AND message_id = ?",
                    (conversation_id, current),
                ).fetchone()
                if row is None:
                    raise MessageNotFound(current)
                rows.append(row)
                current = row["parent_id"]
            rows.reverse()
            return [
                _message(row, self._sibling_ids(connection, conversation_id, row["parent_id"]))
                for row in rows
            ]

    def all_messages(self, conversation_id: str) -> list[StoredMessage]:
        with self._connect() as connection:
            self._require_conversation(connection, conversation_id)
            rows = connection.execute(
                "SELECT * FROM conversation_messages WHERE conversation_id = ? ORDER BY seq",
                (conversation_id,),
            ).fetchall()
            return [
                _message(row, self._sibling_ids(connection, conversation_id, row["parent_id"]))
                for row in rows
            ]

    def _sibling_ids(
        self,
        connection: sqlite3.Connection,
        conversation_id: str,
        parent_id: str | None,
    ) -> list[str]:
        if parent_id is None:
            rows = connection.execute(
                "SELECT message_id FROM conversation_messages "
                "WHERE conversation_id = ? AND parent_id IS NULL ORDER BY seq",
                (conversation_id,),
            ).fetchall()
        else:
            rows = connection.execute(
                "SELECT message_id FROM conversation_messages "
                "WHERE conversation_id = ? AND parent_id = ? ORDER BY seq",
                (conversation_id, parent_id),
            ).fetchall()
        return [row["message_id"] for row in rows]

    def _require_conversation(self, connection: sqlite3.Connection, conversation_id: str) -> None:
        row = connection.execute(
            "SELECT 1 FROM conversations WHERE conversation_id = ?",
            (conversation_id,),
        ).fetchone()
        if row is None:
            raise ConversationNotFound(conversation_id)

    def _require_message(
        self,
        connection: sqlite3.Connection,
        conversation_id: str,
        message_id: str,
    ) -> None:
        row = connection.execute(
            "SELECT 1 FROM conversation_messages WHERE conversation_id = ? AND message_id = ?",
            (conversation_id, message_id),
        ).fetchone()
        if row is None:
            raise MessageNotFound(message_id)


_CONVERSATION_SELECT = """
SELECT c.*, (
  SELECT COUNT(*) FROM conversation_messages m WHERE m.conversation_id = c.conversation_id
) AS message_count
FROM conversations c
"""


def _conversation(row: sqlite3.Row) -> Conversation:
    return Conversation(
        conversation_id=row["conversation_id"],
        title=row["title"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        workspace_id=row["workspace_id"],
        model_alias=row["model_alias"],
        pinned=bool(row["pinned"]),
        archived=bool(row["archived"]),
        active_leaf_id=row["active_leaf_id"],
        message_count=int(row["message_count"]),
    )


def _message(row: sqlite3.Row, sibling_ids: list[str]) -> StoredMessage:
    return StoredMessage(
        message_id=row["message_id"],
        conversation_id=row["conversation_id"],
        parent_id=row["parent_id"],
        seq=int(row["seq"]),
        role=row["role"],
        content=row["content"],
        status=row["status"],
        model_alias=row["model_alias"],
        request_id=row["request_id"],
        prompt_tokens=row["prompt_tokens"],
        completion_tokens=row["completion_tokens"],
        error_code=row["error_code"],
        citations=json.loads(row["citations_json"] or "[]"),
        tool_call_ids=json.loads(row["tool_call_ids_json"] or "[]"),
        created_at=row["created_at"],
        sibling_ids=sibling_ids,
    )


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _encode_cursor(pinned: int, updated_at: str, conversation_id: str) -> str:
    raw = json.dumps([pinned, updated_at, conversation_id], separators=(",", ":"))
    return base64.urlsafe_b64encode(raw.encode("utf-8")).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str) -> tuple[int, str, str]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        pinned, updated_at, conversation_id = json.loads(base64.urlsafe_b64decode(padded))
        return int(pinned), str(updated_at), str(conversation_id)
    except (ValueError, TypeError) as exc:
        raise ValueError("invalid conversation list cursor") from exc

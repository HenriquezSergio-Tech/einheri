from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import zipfile
from pathlib import Path

import pytest
from typer.testing import CliRunner

from einheri.api.schemas import ConversationTurnOptions
from einheri.backup import (
    BACKUP_FORMAT_VERSION,
    DATABASE_MEMBER,
    METADATA_MEMBER,
    create_backup,
    inspect_backup,
    restore_backup,
)
from einheri.cli import main as cli_main
from einheri.config import Settings, load_settings
from einheri.orchestration.conversations import ConversationService, estimate_tokens
from einheri.orchestration.service import OrchestrationService
from einheri.providers.base import ProviderChatRequest, ProviderStreamEvent
from einheri.storage.conversations import ConversationRepository
from einheri.storage.database import (
    CURRENT_SCHEMA_VERSION,
    MIGRATIONS,
    apply_migrations,
    connect,
    schema_status,
)
from einheri.storage.knowledge import KnowledgeRepository
from einheri.storage.repository import TelemetryRepository
from tests.fixtures.fakes import FakeProvider


def _service(settings: Settings, provider: FakeProvider | None = None) -> ConversationService:
    provider = provider or FakeProvider()
    orchestration = OrchestrationService(
        settings,
        provider,
        TelemetryRepository(settings.storage.database_path, settings.storage.log_content),
    )
    return ConversationService(
        settings, ConversationRepository(settings.storage.database_path), orchestration
    )


async def _run(turn) -> list[dict]:
    return [event async for event in turn.events()]


class SlowStreamProvider(FakeProvider):
    """Streams one delta, then blocks until cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.first_delta_sent = asyncio.Event()
        self.closed = False

    async def chat_stream(self, request: ProviderChatRequest):
        self.requests.append(request)
        try:
            yield ProviderStreamEvent(type="response.started", elapsed_ms=0)
            yield ProviderStreamEvent(type="response.delta", delta="partial ans", elapsed_ms=1)
            self.first_delta_sent.set()
            await asyncio.sleep(3600)
            yield ProviderStreamEvent(type="response.delta", delta="never", elapsed_ms=2)
        finally:
            self.closed = True


def _v1_database(path: Path) -> None:
    with connect(path) as connection:
        apply_migrations(connection, MIGRATIONS[:1], supported_version=1)


# Migration and backup


def test_migration_from_schema_1_adds_conversation_tables(tmp_path: Path):
    database = tmp_path / "einheri.db"
    _v1_database(database)
    with connect(database) as connection:
        connection.execute(
            "INSERT INTO knowledge_collections VALUES ('c1', 'docs', 'kept', 'now', 'now')"
        )
    assert schema_status(database)["schema_version"] == 1
    assert schema_status(database)["pending"] == [
        {"version": 2, "name": "conversations", "rollback": "BACKUP_REQUIRED"}
    ]

    repository = ConversationRepository(database)

    status = schema_status(database)
    assert status["schema_version"] == CURRENT_SCHEMA_VERSION == 2
    assert status["status"] == "current"
    assert repository.counts() == {"conversations": 0, "messages": 0}
    with connect(database) as connection:
        row = connection.execute(
            "SELECT description FROM knowledge_collections WHERE collection_id = 'c1'"
        ).fetchone()
    assert row["description"] == "kept"


def test_restore_of_0_1_1_backup_migrates_and_keeps_data(tmp_path: Path):
    source = tmp_path / "old.db"
    _v1_database(source)
    with connect(source) as connection:
        connection.execute(
            "INSERT INTO knowledge_collections VALUES ('c1', 'docs', 'from 0.1.1', 'now', 'now')"
        )
    db_bytes = source.read_bytes()
    backup = tmp_path / "einheri-backup-0.1.1.zip"
    metadata = {
        "backup_format_version": BACKUP_FORMAT_VERSION,
        "created_at": "2026-12-01T00:00:00Z",
        "einheri_version": "0.1.1",
        "schema_version": 1,
        "supported_schema_version": 1,
        "database_size_bytes": len(db_bytes),
        "database_sha256": hashlib.sha256(db_bytes).hexdigest(),
        "source_database": "einheri.db",
    }
    with zipfile.ZipFile(backup, "w") as archive:
        archive.writestr(METADATA_MEMBER, json.dumps(metadata))
        archive.writestr(DATABASE_MEMBER, db_bytes)
    settings = Settings()
    settings.storage.database_path = tmp_path / "live" / "einheri.db"

    assert inspect_backup(backup)["schema_version"] == 1
    result = restore_backup(settings, backup, force=True)

    assert result["restored"] is True
    status = schema_status(settings.storage.database_path)
    assert status["schema_version"] == 2
    assert [item["version"] for item in status["applied"]] == [1, 2]
    collection = KnowledgeRepository(settings.storage.database_path).get_collection("docs")
    assert collection.description == "from 0.1.1"
    assert ConversationRepository(settings.storage.database_path).counts()["conversations"] == 0


def test_backup_records_conversation_counts_and_inspect_warns(tmp_path: Path, monkeypatch):
    settings = Settings()
    settings.storage.database_path = tmp_path / "einheri.db"
    repository = ConversationRepository(settings.storage.database_path)
    conversation = repository.create(title="t")
    repository.add_message(conversation.conversation_id, parent_id=None, role="user", content="hi")

    record = create_backup(settings, tmp_path / "backups")

    assert record.metadata["conversation_count"] == 1
    assert record.metadata["conversation_message_count"] == 1
    assert inspect_backup(record.path)["conversation_count"] == 1
    result = CliRunner().invoke(cli_main.app, ["backup", "inspect", str(record.path)])
    assert result.exit_code == 0
    assert "conversations: 1 (1 messages)" in result.output
    assert "contains conversation message text" in result.output


# Branching


@pytest.mark.asyncio
async def test_edit_and_regenerate_keep_sibling_branches(settings):
    service = _service(settings)
    conversation = service.create()
    cid = conversation.conversation_id
    options = ConversationTurnOptions()

    await _run(service.start_turn(cid, options, content="first question"))
    first_branch = service.messages(cid)
    original_user, original_reply = first_branch
    await _run(service.start_turn(cid, options, regenerate=original_reply.message_id))
    after_regenerate = service.messages(cid)
    await _run(
        service.start_turn(
            cid, options, content="edited question", edit_of=original_user.message_id
        )
    )
    after_edit = service.messages(cid)

    # Regenerate: same user message, a second sibling reply, now active.
    assert after_regenerate[0].message_id == original_user.message_id
    assert after_regenerate[1].message_id != original_reply.message_id
    assert after_regenerate[1].sibling_ids == [
        original_reply.message_id,
        after_regenerate[1].message_id,
    ]
    # Edit: a sibling of the original user message at the root, now active.
    assert after_edit[0].content == "edited question"
    assert after_edit[0].parent_id is None
    assert after_edit[0].sibling_ids == [original_user.message_id, after_edit[0].message_id]
    # Nothing was overwritten.
    stored = service.repository.all_messages(cid)
    assert [message.content for message in stored if message.role == "user"] == [
        "first question",
        "edited question",
    ]
    assert len([message for message in stored if message.role == "assistant"]) == 3
    # The old branch is still reachable and can be made active again.
    service.update(cid, active_leaf_id=original_reply.message_id)
    assert [message.message_id for message in service.messages(cid)] == [
        original_user.message_id,
        original_reply.message_id,
    ]


@pytest.mark.asyncio
async def test_regenerate_replays_branch_without_the_replaced_reply(settings):
    provider = FakeProvider()
    service = _service(settings, provider)
    cid = service.create().conversation_id
    await _run(service.start_turn(cid, ConversationTurnOptions(), content="question one"))
    reply = service.messages(cid)[-1]

    await _run(service.start_turn(cid, ConversationTurnOptions(), regenerate=reply.message_id))

    sent = provider.requests[-1].messages
    assert [message.content for message in sent] == ["question one"]


# Context assembly


@pytest.mark.asyncio
async def test_history_budget_drops_oldest_turns_first(settings):
    settings.conversations.context_tokens["local-fast"] = 1024
    provider = FakeProvider()
    service = _service(settings, provider)
    cid = service.create().conversation_id
    repository = service.repository
    parent = None
    for index in range(6):
        user = repository.add_message(
            cid, parent_id=parent, role="user", content=f"question {index} " + "x" * 600
        )
        reply = repository.add_message(
            cid, parent_id=user.message_id, role="assistant", content=f"answer {index}"
        )
        parent = reply.message_id

    turn = service.start_turn(cid, ConversationTurnOptions(max_tokens=128), content="newest")
    await _run(turn)

    sent = [message.content for message in provider.requests[-1].messages]
    assert sent[-1] == "newest"
    assert sent[0].startswith("question ")
    kept_questions = [content for content in sent if content.startswith("question ")]
    assert kept_questions[-1].startswith("question 5")
    assert "question 0" not in " ".join(sent)
    assert turn.history.dropped > 0
    assert turn.history.sent == len(sent) - 1
    assert turn.history.estimated_tokens <= turn.history.budget_tokens
    assert sum(estimate_tokens(content) for content in sent[:-1]) == turn.history.estimated_tokens


@pytest.mark.asyncio
async def test_history_respects_max_messages_limit(settings):
    settings.limits.max_messages = 5
    provider = FakeProvider()
    service = _service(settings, provider)
    cid = service.create().conversation_id
    for index in range(4):
        await _run(service.start_turn(cid, ConversationTurnOptions(), content=f"q{index}"))

    await _run(service.start_turn(cid, ConversationTurnOptions(), content="last"))

    sent = provider.requests[-1].messages
    assert len(sent) <= 5
    assert sent[0].role == "user"
    assert sent[-1].content == "last"


@pytest.mark.asyncio
async def test_error_replies_are_not_replayed(settings):
    provider = FakeProvider(timeout=True)
    service = _service(settings, provider)
    cid = service.create().conversation_id
    events = await _run(service.start_turn(cid, ConversationTurnOptions(), content="will fail"))
    assert events[-1]["event"] == "conversation.turn.failed"
    assert events[-2]["event"] == "response.error"
    failed = service.messages(cid)[-1]
    assert failed.status == "error"
    assert failed.error_code == "INFERENCE_TIMEOUT"

    provider.timeout = False
    await _run(service.start_turn(cid, ConversationTurnOptions(), content="try again"))

    sent = [message.content for message in provider.requests[-1].messages]
    assert sent == ["will fail", "try again"]


# Cancellation


@pytest.mark.asyncio
async def test_cancellation_persists_partial_output(settings):
    provider = SlowStreamProvider()
    service = _service(settings, provider)
    cid = service.create().conversation_id
    turn = service.start_turn(cid, ConversationTurnOptions(), content="tell me a long story")
    events: list[dict] = []

    async def consume() -> None:
        async for event in turn.events():
            events.append(event)

    consumer = asyncio.create_task(consume())
    await asyncio.wait_for(provider.first_delta_sent.wait(), timeout=5)
    await asyncio.sleep(0)
    assert service.is_busy(cid)
    assert service.cancel(cid) is True
    await asyncio.wait_for(consumer, timeout=5)

    names = [event["event"] for event in events]
    assert "response.delta" in names
    assert names[-1] == "conversation.turn.cancelled"
    reply = service.messages(cid)[-1]
    assert reply.role == "assistant"
    assert reply.status == "cancelled"
    assert reply.content == "partial ans"
    assert events[-1]["message"]["message_id"] == reply.message_id
    assert provider.closed is True
    assert not service.is_busy(cid)
    rows = TelemetryRepository(settings.storage.database_path).recent()
    assert rows[0]["status"] == "cancelled"
    assert rows[0]["error_code"] == "CANCELLED"


@pytest.mark.asyncio
async def test_cancelled_partial_reply_is_replayed_as_history(settings):
    provider = SlowStreamProvider()
    service = _service(settings, provider)
    cid = service.create().conversation_id
    turn = service.start_turn(cid, ConversationTurnOptions(), content="first")
    consumer = asyncio.create_task(_run(turn))
    await asyncio.wait_for(provider.first_delta_sent.wait(), timeout=5)
    service.cancel(cid)
    await asyncio.wait_for(consumer, timeout=5)

    fast = FakeProvider()
    service.orchestration.provider = fast
    await _run(service.start_turn(cid, ConversationTurnOptions(), content="second"))

    assert [message.content for message in fast.requests[-1].messages] == [
        "first",
        "partial ans",
        "second",
    ]


@pytest.mark.asyncio
async def test_second_turn_while_busy_is_rejected(settings):
    from einheri.orchestration.service import OrchestrationError

    provider = SlowStreamProvider()
    service = _service(settings, provider)
    cid = service.create().conversation_id
    turn = service.start_turn(cid, ConversationTurnOptions(), content="first")
    consumer = asyncio.create_task(_run(turn))
    await asyncio.wait_for(provider.first_delta_sent.wait(), timeout=5)

    with pytest.raises(OrchestrationError) as exc_info:
        service.start_turn(cid, ConversationTurnOptions(), content="second")
    assert exc_info.value.code == "CONVERSATION_BUSY"
    with pytest.raises(OrchestrationError):
        service.delete(cid)

    service.cancel(cid)
    await asyncio.wait_for(consumer, timeout=5)
    assert [message.content for message in service.messages(cid)][0] == "first"


@pytest.mark.asyncio
async def test_invalid_turn_writes_nothing(settings):
    from einheri.orchestration.service import OrchestrationError

    service = _service(settings)
    cid = service.create().conversation_id

    with pytest.raises(OrchestrationError) as exc_info:
        service.start_turn(cid, ConversationTurnOptions(model="gpt-unknown"), content="hi")

    assert exc_info.value.code == "INVALID_REQUEST"
    for options, content in (
        (ConversationTurnOptions(max_tokens=settings.limits.max_tokens_limit + 1), "hi"),
        (ConversationTurnOptions(), "x" * (settings.limits.max_message_chars + 1)),
    ):
        with pytest.raises(OrchestrationError) as exc_info:
            service.start_turn(cid, options, content=content)
        assert exc_info.value.code == "INVALID_REQUEST"
    assert service.repository.counts()["messages"] == 0


# Delete and export


@pytest.mark.asyncio
async def test_delete_is_a_hard_delete(settings):
    marker = "hard-delete-marker-7f3a9c"
    service = _service(settings)
    keep = service.create(title="keep")
    gone = service.create(title="gone")
    await _run(service.start_turn(gone.conversation_id, ConversationTurnOptions(), content=marker))
    await _run(service.start_turn(keep.conversation_id, ConversationTurnOptions(), content="other"))
    database = settings.storage.database_path
    assert marker.encode() in database.read_bytes()

    service.delete(gone.conversation_id)

    with connect(database) as connection:
        remaining = connection.execute(
            "SELECT COUNT(*) FROM conversation_messages WHERE conversation_id = ?",
            (gone.conversation_id,),
        ).fetchone()[0]
    assert remaining == 0
    assert marker.encode() not in database.read_bytes()
    assert [item.conversation_id for item in service.list()[0]] == [keep.conversation_id]

    deleted = service.delete_all()
    assert deleted == 1
    assert service.repository.counts() == {"conversations": 0, "messages": 0}
    assert b"other" not in database.read_bytes()


@pytest.mark.asyncio
async def test_export_json_has_all_branches_and_markdown_has_active_branch(settings):
    service = _service(settings)
    cid = service.create(title="Export me").conversation_id
    await _run(service.start_turn(cid, ConversationTurnOptions(), content="original"))
    user = service.messages(cid)[0]
    await _run(
        service.start_turn(
            cid, ConversationTurnOptions(), content="edited", edit_of=user.message_id
        )
    )

    exported = service.export(cid, "json")
    markdown = service.export(cid, "markdown")

    assert exported["format"] == "einheri.conversation.v1"
    assert exported["conversation"]["title"] == "Export me"
    assert [
        message["content"] for message in exported["messages"] if message["role"] == "user"
    ] == [
        "original",
        "edited",
    ]
    assert markdown.startswith("# Export me\n")
    assert "edited" in markdown
    assert "original" not in markdown


def test_list_is_paginated_pinned_first(settings):
    repository = ConversationRepository(settings.storage.database_path)
    created = [repository.create(title=f"c{index}") for index in range(5)]
    repository.update(created[0].conversation_id, pinned=True)
    repository.update(created[1].conversation_id, archived=True)

    first, cursor = repository.list(limit=2)
    second, last_cursor = repository.list(limit=2, cursor=cursor)
    archived, _ = repository.list(archived=True)

    assert first[0].conversation_id == created[0].conversation_id
    assert cursor is not None
    listed = [item.conversation_id for item in [*first, *second]]
    assert len(listed) == len(set(listed)) == 4
    assert created[1].conversation_id not in listed
    assert last_cursor is None
    assert [item.conversation_id for item in archived] == [created[1].conversation_id]
    with pytest.raises(ValueError):
        repository.list(cursor="not-a-cursor")


def test_title_comes_from_first_user_message(settings):
    repository = ConversationRepository(settings.storage.database_path)
    conversation = repository.create(title="")
    repository.add_message(
        conversation.conversation_id,
        parent_id=None,
        role="user",
        content="How do   migrations\nwork?",
        title_if_untitled="How do migrations work?",
    )
    repository.add_message(
        conversation.conversation_id,
        parent_id=None,
        role="user",
        content="other",
        title_if_untitled="other",
    )

    assert repository.get(conversation.conversation_id).title == "How do migrations work?"


# Settings and persistence switch


def test_conversation_settings_from_environment(tmp_path: Path):
    settings = load_settings(
        tmp_path / "missing.yaml",
        env={
            "EINHERI_CONVERSATIONS_ENABLED": "false",
            "EINHERI_CONVERSATION_CONTEXT_TOKENS_LOCAL_GENERAL": "8192",
            "EINHERI_API_ALLOWED_HOSTS": "einheri.internal:8090, other",
            "EINHERI_API_ALLOWED_ORIGINS": "http://127.0.0.1:8090",
            "EINHERI_DATABASE_PATH": str(tmp_path / "db.sqlite"),
        },
    )

    assert settings.conversations.enabled is False
    assert settings.conversations.context_tokens["local-general"] == 8192
    assert settings.conversations.context_tokens["local-fast"] == 4096
    assert settings.api.allowed_hosts == ["einheri.internal:8090", "other"]
    assert settings.api.allowed_origins == ["http://127.0.0.1:8090"]
    assert Settings().conversations.enabled is True


class ChatCliFakeProvider:
    async def close(self) -> None:
        return None


def _patch_chat_cli(monkeypatch, settings: Settings, provider: FakeProvider) -> None:
    async def fake_service(_settings, **_kwargs):
        orchestration = OrchestrationService(
            settings, provider, TelemetryRepository(settings.storage.database_path)
        )
        return orchestration, ChatCliFakeProvider()

    monkeypatch.setattr(cli_main, "load_settings", lambda: settings)
    monkeypatch.setattr(cli_main, "_service", fake_service)
    monkeypatch.setattr(cli_main, "_resolve_workspace", lambda *_args, **_kwargs: None)


def test_ein_chat_saves_and_resumes_history(monkeypatch, settings):
    provider = FakeProvider()
    _patch_chat_cli(monkeypatch, settings, provider)

    first = CliRunner().invoke(cli_main.app, ["chat"], input="hello chat\n/exit\n")
    assert first.exit_code == 0, first.output
    assert "answer from qwen3:4b-instruct" in first.output
    repository = ConversationRepository(settings.storage.database_path)
    items, _ = repository.list()
    assert len(items) == 1
    cid = items[0].conversation_id
    assert items[0].title == "hello chat"

    second = CliRunner().invoke(
        cli_main.app, ["chat", "--resume", "last"], input="follow up\n/retry\n"
    )
    assert second.exit_code == 0, second.output
    assert [message.content for message in provider.requests[-2].messages] == [
        "hello chat",
        "answer from qwen3:4b-instruct",
        "follow up",
    ]
    branch = repository.branch(cid)
    assert len(branch[-1].sibling_ids) == 2

    listed = CliRunner().invoke(cli_main.app, ["conversations", "list"])
    shown = CliRunner().invoke(cli_main.app, ["conversations", "show", cid])
    renamed = CliRunner().invoke(cli_main.app, ["conversations", "rename", cid, "Renamed"])
    exported = CliRunner().invoke(
        cli_main.app, ["conversations", "export", cid, "--format", "json"]
    )
    refused = CliRunner().invoke(cli_main.app, ["conversations", "delete", cid])
    deleted = CliRunner().invoke(cli_main.app, ["conversations", "delete", cid, "--yes"])

    assert cid in listed.output
    assert "follow up" in shown.output
    assert "[branch 2/2]" in shown.output
    assert renamed.exit_code == 0 and "Renamed" in renamed.output
    assert json.loads(exported.output)["conversation"]["title"] == "Renamed"
    assert refused.exit_code == 2
    assert deleted.exit_code == 0
    assert repository.counts() == {"conversations": 0, "messages": 0}


def test_ein_chat_with_persistence_disabled_stores_nothing(monkeypatch, settings):
    settings.conversations.enabled = False
    provider = FakeProvider()
    _patch_chat_cli(monkeypatch, settings, provider)

    result = CliRunner().invoke(cli_main.app, ["chat"], input="secret plans\nmore\n/exit\n")

    assert result.exit_code == 0, result.output
    assert "not saved" in result.output
    assert [message.content for message in provider.requests[-1].messages] == [
        "secret plans",
        "answer from qwen3:4b-instruct",
        "more",
    ]
    with connect(settings.storage.database_path) as connection:
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        if "conversations" in tables:
            assert connection.execute("SELECT COUNT(*) FROM conversations").fetchone()[0] == 0
            assert (
                connection.execute("SELECT COUNT(*) FROM conversation_messages").fetchone()[0] == 0
            )
    assert b"secret plans" not in settings.storage.database_path.read_bytes()


def test_benchmark_turns_reports_per_turn_metadata_without_content(monkeypatch, settings):
    provider = FakeProvider()
    _patch_chat_cli(monkeypatch, settings, provider)

    result = CliRunner().invoke(
        cli_main.app, ["benchmark", "benchmark prompt", "--turns", "3", "--no-knowledge"]
    )

    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert [row["turn"] for row in data["turns"]] == [1, 2, 3]
    assert [row["history_sent"] for row in data["turns"]] == [0, 2, 4]
    assert "answer from" not in result.output
    assert "benchmark prompt" not in result.output
    assert ConversationRepository(settings.storage.database_path).counts()["messages"] == 0


def test_repository_rejects_unknown_role_and_cross_conversation_parent(settings):
    repository = ConversationRepository(settings.storage.database_path)
    first = repository.create(title="a")
    second = repository.create(title="b")
    message = repository.add_message(
        first.conversation_id, parent_id=None, role="user", content="x"
    )

    with pytest.raises(ValueError):
        repository.add_message(first.conversation_id, parent_id=None, role="system", content="x")
    with pytest.raises(KeyError):
        repository.add_message(
            second.conversation_id, parent_id=message.message_id, role="user", content="y"
        )
    with (
        pytest.raises(sqlite3.IntegrityError),
        connect(settings.storage.database_path) as connection,
    ):
        connection.execute(
            "UPDATE conversation_messages SET status = 'approved' WHERE message_id = ?",
            (message.message_id,),
        )

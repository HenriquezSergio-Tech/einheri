"""Conversation turns: server-side context assembly, streaming, cancellation, export.

History is untrusted input. Authority for a turn (cloud use, sensitivity, tools,
mutations) comes only from the turn's own options and host policy; nothing here reads
authority from stored messages, and nothing here stores authority.
"""

from __future__ import annotations

import asyncio
import logging
import math
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from pydantic import ValidationError

from einheri.api.schemas import (
    ChatMessage,
    ChatRequest,
    CloudPreviewRequest,
    CloudPreviewResponse,
    ConversationTurnOptions,
)
from einheri.config import Settings
from einheri.orchestration.service import (
    OrchestrationError,
    OrchestrationService,
)
from einheri.storage.conversations import (
    Conversation,
    ConversationNotFound,
    ConversationRepository,
    MessageNotFound,
    StoredMessage,
)

logger = logging.getLogger(__name__)

SYSTEM_RESERVE_TOKENS = 256
DEFAULT_TURN_MAX_TOKENS = 1000
EXPORT_FORMAT = "einheri.conversation.v1"


def estimate_tokens(text: str) -> int:
    """Conservative, tokenizer-free estimate: about three characters per token."""
    return math.ceil(len(text) / 3) + 4


@dataclass(frozen=True)
class HistoryStats:
    available: int
    sent: int
    dropped: int
    estimated_tokens: int
    budget_tokens: int
    budget_alias: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "available": self.available,
            "sent": self.sent,
            "dropped": self.dropped,
            "estimated_tokens": self.estimated_tokens,
            "budget_tokens": self.budget_tokens,
            "budget_alias": self.budget_alias,
        }


@dataclass
class ConversationTurn:
    conversation_id: str
    request_id: str
    request: ChatRequest
    history: HistoryStats
    parent_id: str | None
    user_message_id: str | None
    interruptible: bool
    queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    task: asyncio.Task | None = None
    cancel_requested: bool = False
    assistant_message: StoredMessage | None = None
    finished: asyncio.Event = field(default_factory=asyncio.Event)

    def cancel(self) -> None:
        if self.finished.is_set():
            return
        self.cancel_requested = True
        # Only plain local streaming is interrupted mid-call. Cloud and tool turns must
        # settle budgets and close tool records, so they stop when the call returns.
        if self.interruptible and self.task is not None and not self.task.done():
            self.task.cancel()

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        while True:
            event = await self.queue.get()
            if event is None:
                return
            yield event


class ConversationService:
    def __init__(
        self,
        settings: Settings,
        repository: ConversationRepository,
        orchestration: OrchestrationService | None = None,
    ) -> None:
        self.settings = settings
        self.repository = repository
        self.orchestration = orchestration
        self._active: dict[str, ConversationTurn] = {}

    # Conversation management

    def create(
        self,
        *,
        title: str | None = None,
        workspace_id: str | None = None,
        model_alias: str | None = None,
    ) -> Conversation:
        if model_alias is not None:
            self._validate_alias(model_alias)
        return self.repository.create(
            title=_clean_title(title or "", self.settings.conversations.title_max_chars),
            workspace_id=workspace_id,
            model_alias=model_alias,
        )

    def get(self, conversation_id: str) -> Conversation:
        try:
            return self.repository.get(conversation_id)
        except ConversationNotFound as exc:
            raise _not_found(conversation_id) from exc

    def list(
        self,
        *,
        limit: int = 20,
        cursor: str | None = None,
        archived: bool = False,
    ) -> tuple[list[Conversation], str | None]:
        try:
            return self.repository.list(limit=limit, cursor=cursor, archived=archived)
        except ValueError as exc:
            raise OrchestrationError("INVALID_REQUEST", str(exc)) from exc

    def update(self, conversation_id: str, **changes: Any) -> Conversation:
        if changes.get("model_alias") is not None:
            self._validate_alias(changes["model_alias"])
        if changes.get("title") is not None:
            changes["title"] = _clean_title(
                changes["title"], self.settings.conversations.title_max_chars
            )
        try:
            return self.repository.update(conversation_id, **changes)
        except ConversationNotFound as exc:
            raise _not_found(conversation_id) from exc
        except MessageNotFound as exc:
            raise _message_not_found(str(exc.args[0])) from exc

    def delete(self, conversation_id: str) -> None:
        self._reject_if_busy(conversation_id)
        try:
            self.repository.delete(conversation_id)
        except ConversationNotFound as exc:
            raise _not_found(conversation_id) from exc

    def delete_all(self) -> int:
        if self._active:
            raise OrchestrationError(
                "CONVERSATION_BUSY",
                "A conversation turn is in progress; cancel it before deleting everything.",
            )
        return self.repository.delete_all()

    def messages(self, conversation_id: str) -> list[StoredMessage]:
        try:
            return self.repository.branch(conversation_id)
        except ConversationNotFound as exc:
            raise _not_found(conversation_id) from exc

    def is_busy(self, conversation_id: str) -> bool:
        return conversation_id in self._active

    # Turns

    def start_turn(
        self,
        conversation_id: str,
        options: ConversationTurnOptions,
        *,
        content: str | None = None,
        edit_of: str | None = None,
        regenerate: str | None = None,
        request_id: str | None = None,
        extra_metadata: dict[str, Any] | None = None,
    ) -> ConversationTurn:
        """Validate and assemble a turn, store the user message, and start generation.

        Exactly one of ``content`` (a new or edited user message) and ``regenerate`` (a
        message id whose reply is regenerated) must be given. Nothing is written when
        validation fails.
        """
        if (content is None) == (regenerate is None):
            raise OrchestrationError(
                "INVALID_REQUEST", "A turn needs either message content or a regenerate target."
            )
        self._reject_if_busy(conversation_id)
        self._require_orchestration()
        conversation = self.get(conversation_id)
        if regenerate is not None:
            target = self._message(conversation_id, regenerate)
            parent_id = target.parent_id if target.role == "assistant" else target.message_id
            if parent_id is None:
                raise OrchestrationError(
                    "INVALID_REQUEST", "Only replies to a user message can be regenerated."
                )
            prior = self._branch_to(conversation_id, parent_id)
            new_message = None
        else:
            if edit_of is not None:
                edited = self._message(conversation_id, edit_of)
                if edited.role != "user":
                    raise OrchestrationError("INVALID_REQUEST", "Only user messages can be edited.")
                parent_id = edited.parent_id
            else:
                parent_id = conversation.active_leaf_id
            prior = self._branch_to(conversation_id, parent_id) if parent_id else []
            new_message = content
        request, stats = self._assemble(
            conversation,
            prior,
            new_message,
            options,
            extra_metadata=extra_metadata or {},
        )
        turn_request_id = request_id or str(uuid4())
        user_message_id = None
        assistant_parent_id = parent_id
        if new_message is not None:
            stored = self.repository.add_message(
                conversation_id,
                parent_id=parent_id,
                role="user",
                content=new_message,
                title_if_untitled=_clean_title(
                    new_message, self.settings.conversations.title_max_chars
                ),
            )
            user_message_id = stored.message_id
            assistant_parent_id = stored.message_id
        turn = ConversationTurn(
            conversation_id=conversation_id,
            request_id=turn_request_id,
            request=request,
            history=stats,
            parent_id=assistant_parent_id,
            user_message_id=user_message_id,
            interruptible=request.execution_mode == "local_only" and not request.tools_enabled,
        )
        turn.queue.put_nowait(
            {
                "event": "conversation.turn.started",
                "conversation_id": conversation_id,
                "request_id": turn_request_id,
                "user_message_id": user_message_id,
                "parent_id": assistant_parent_id,
                "history": stats.to_dict(),
            }
        )
        self._active[conversation_id] = turn
        turn.task = asyncio.create_task(self._drive(turn))
        return turn

    def cancel(self, conversation_id: str) -> bool:
        turn = self._active.get(conversation_id)
        if turn is None:
            return False
        turn.cancel()
        return True

    async def cloud_preview(
        self,
        conversation_id: str,
        options: ConversationTurnOptions,
        *,
        content: str,
        extra_metadata: dict[str, Any] | None = None,
    ) -> CloudPreviewResponse:
        orchestration = self._require_orchestration()
        conversation = self.get(conversation_id)
        prior = (
            self._branch_to(conversation_id, conversation.active_leaf_id)
            if conversation.active_leaf_id
            else []
        )
        request, _stats = self._assemble(
            conversation, prior, content, options, extra_metadata=extra_metadata or {}
        )
        return await orchestration.cloud_preview(
            CloudPreviewRequest.model_validate(request.model_dump())
        )

    # Export

    def export(self, conversation_id: str, fmt: str = "json") -> dict[str, Any] | str:
        conversation = self.get(conversation_id)
        if fmt == "json":
            return {
                "format": EXPORT_FORMAT,
                "exported_at": datetime.now(UTC).isoformat(),
                "conversation": conversation.to_dict(),
                "messages": [
                    message.to_dict() for message in self.repository.all_messages(conversation_id)
                ],
            }
        if fmt in {"markdown", "md"}:
            return _markdown(conversation, self.messages(conversation_id))
        raise OrchestrationError("INVALID_REQUEST", "Export format must be json or markdown.")

    # Internals

    async def _drive(self, turn: ConversationTurn) -> None:
        parts: list[str] = []
        response: dict[str, Any] | None = None
        status = "complete"
        error: OrchestrationError | None = None
        try:
            orchestration = self._require_orchestration()
            async with aclosing(
                orchestration.chat_stream(turn.request, request_id=turn.request_id)
            ) as stream:
                async for event in stream:
                    name = event.get("event")
                    if name == "response.delta":
                        parts.append(str(event.get("delta") or ""))
                    elif name == "response.completed" and isinstance(event.get("response"), dict):
                        response = event["response"]
                    turn.queue.put_nowait(event)
            if turn.cancel_requested:
                status = "cancelled"
        except asyncio.CancelledError:
            status = "cancelled"
        except OrchestrationError as exc:
            status = "error"
            error = exc
        except Exception as exc:  # pragma: no cover - defensive: always close the turn
            logger.exception("conversation_turn_failed")
            status = "error"
            error = OrchestrationError("INTERNAL_ERROR", "Conversation turn failed.")
            error.__cause__ = exc
        finally:
            self._finish(turn, status, parts, response, error)

    def _finish(
        self,
        turn: ConversationTurn,
        status: str,
        parts: list[str],
        response: dict[str, Any] | None,
        error: OrchestrationError | None,
    ) -> None:
        try:
            if error is not None:
                turn.queue.put_nowait(
                    {
                        "event": "response.error",
                        "error": {
                            "code": error.code,
                            "message": error.message,
                            "request_id": turn.request_id,
                            "details": error.details,
                        },
                    }
                )
            content = (
                str(response.get("content") or "")
                if response is not None and status != "error"
                else "".join(parts)
            )
            usage = (response or {}).get("usage") or {}
            knowledge = (response or {}).get("knowledge") or {}
            tools = (response or {}).get("tools") or {}
            try:
                stored = self.repository.add_message(
                    turn.conversation_id,
                    parent_id=turn.parent_id,
                    role="assistant",
                    content=content,
                    status=status,
                    model_alias=(response or {}).get("model_alias") or turn.request.force_model,
                    request_id=turn.request_id,
                    prompt_tokens=usage.get("prompt_tokens"),
                    completion_tokens=usage.get("completion_tokens"),
                    error_code=error.code if error is not None else None,
                    citations=list(knowledge.get("citations") or []),
                    tool_call_ids=[
                        str(call.get("tool_call_id"))
                        for call in tools.get("calls") or []
                        if isinstance(call, dict) and call.get("tool_call_id")
                    ],
                )
            except (ConversationNotFound, MessageNotFound):
                # The conversation was deleted while the turn ran; keep nothing.
                stored = None
            turn.assistant_message = stored
            terminal = {
                "complete": "conversation.turn.completed",
                "cancelled": "conversation.turn.cancelled",
                "error": "conversation.turn.failed",
            }[status]
            turn.queue.put_nowait(
                {
                    "event": terminal,
                    "conversation_id": turn.conversation_id,
                    "request_id": turn.request_id,
                    "message": stored.to_dict() if stored is not None else None,
                    "history": turn.history.to_dict(),
                }
            )
        finally:
            if self._active.get(turn.conversation_id) is turn:
                del self._active[turn.conversation_id]
            turn.queue.put_nowait(None)
            turn.finished.set()

    def _assemble(
        self,
        conversation: Conversation,
        prior: list[StoredMessage],
        new_message: str | None,
        options: ConversationTurnOptions,
        *,
        extra_metadata: dict[str, Any],
    ) -> tuple[ChatRequest, HistoryStats]:
        limits = self.settings.limits
        model = options.model or conversation.model_alias
        if model is not None:
            self._validate_alias(model)
        max_tokens = options.max_tokens
        if max_tokens is not None and max_tokens > limits.max_tokens_limit:
            raise OrchestrationError("INVALID_REQUEST", "max_tokens exceeds the configured limit")
        if new_message is not None and len(new_message) > limits.max_message_chars:
            raise OrchestrationError("INVALID_REQUEST", "A message exceeds the size limit")
        effective_max_tokens = max_tokens or DEFAULT_TURN_MAX_TOKENS
        budget_alias = self._budget_alias(model, options.execution_mode)
        context_tokens = self.settings.conversations.context_tokens[budget_alias]

        candidates = [
            message
            for message in prior
            if message.content.strip()
            and (
                message.status == "complete"
                or (message.status == "cancelled" and message.role == "assistant")
            )
        ]
        if new_message is None:
            # Regenerate: the newest stored user message is the prompt being answered.
            if not candidates or candidates[-1].role != "user":
                raise OrchestrationError(
                    "INVALID_REQUEST", "Regenerate needs a stored user message to answer."
                )
            latest = ChatMessage(role="user", content=candidates[-1].content)
            candidates = candidates[:-1]
        else:
            latest = ChatMessage(role="user", content=new_message)

        knowledge_reserve = 0
        if options.knowledge is not None:
            context_chars = (
                options.knowledge.context_max_chars
                or self.settings.knowledge.chat_context_max_chars
            )
            knowledge_reserve = math.ceil(context_chars / 3)
        budget = (
            context_tokens
            - effective_max_tokens
            - estimate_tokens(latest.content)
            - knowledge_reserve
            - SYSTEM_RESERVE_TOKENS
        )
        selected: list[StoredMessage] = []
        used_tokens = 0
        used_chars = len(latest.content)
        for message in reversed(candidates):
            cost = estimate_tokens(message.content)
            if (
                used_tokens + cost > budget
                or len(selected) + 2 > limits.max_messages
                or used_chars + len(message.content) + 1 > limits.max_prompt_chars
                or len(message.content) > limits.max_message_chars
            ):
                break
            selected.append(message)
            used_tokens += cost
            used_chars += len(message.content) + 1
        selected.reverse()
        while selected and selected[0].role != "user":
            used_tokens -= estimate_tokens(selected[0].content)
            selected.pop(0)
        stats = HistoryStats(
            available=len(candidates),
            sent=len(selected),
            dropped=len(candidates) - len(selected),
            estimated_tokens=used_tokens,
            budget_tokens=max(budget, 0),
            budget_alias=budget_alias,
        )
        metadata: dict[str, Any] = {
            **extra_metadata,
            "client_surface": extra_metadata.get("client_surface", "conversation_api"),
            "conversation_id": conversation.conversation_id,
            "history_available": stats.available,
            "history_sent": stats.sent,
            "history_dropped": stats.dropped,
        }
        if conversation.workspace_id and "workspace_id" not in metadata:
            metadata["workspace_id"] = conversation.workspace_id
        payload: dict[str, Any] = {
            "messages": [
                *(ChatMessage(role=message.role, content=message.content) for message in selected),
                latest,
            ],
            "task_type": options.task_type,
            "force_model": model,
            "execution_mode": options.execution_mode,
            "allow_cloud": options.allow_cloud,
            "allow_knowledge_cloud": options.allow_knowledge_cloud,
            "sensitivity": options.sensitivity,
            "fallback_to_local": options.fallback_to_local,
            "metadata": metadata,
            "knowledge": options.knowledge,
            "tools_enabled": options.tools_enabled,
            "allow_mutations": options.allow_mutations,
        }
        if "temperature" in options.model_fields_set:
            payload["temperature"] = options.temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        try:
            request = ChatRequest.model_validate(payload)
        except ValidationError as exc:
            raise OrchestrationError(
                "INVALID_REQUEST",
                "Conversation turn request is invalid.",
                {"errors": exc.errors(include_input=False)},
            ) from exc
        return request, stats

    def _budget_alias(self, model: str | None, execution_mode: str) -> str:
        context_tokens = self.settings.conversations.context_tokens
        if model is not None and model in context_tokens:
            return model
        if model == self.settings.cloud.expert_alias:
            return "cloud-expert"
        if model == self.settings.cloud.fast_alias:
            return "cloud-fast"
        if execution_mode == "cloud_direct":
            return "cloud-fast"
        return "local-fast"

    def _validate_alias(self, alias: str) -> None:
        known = {*self.settings.local_model_aliases, *self.settings.cloud_model_aliases}
        if alias not in known:
            raise OrchestrationError(
                "INVALID_REQUEST", "Unknown model alias.", {"model_alias": alias}
            )

    def _message(self, conversation_id: str, message_id: str) -> StoredMessage:
        try:
            return self.repository.get_message(conversation_id, message_id)
        except MessageNotFound as exc:
            raise _message_not_found(message_id) from exc

    def _branch_to(self, conversation_id: str, leaf_id: str | None) -> list[StoredMessage]:
        if leaf_id is None:
            return []
        try:
            return self.repository.branch(conversation_id, leaf_id)
        except ConversationNotFound as exc:
            raise _not_found(conversation_id) from exc
        except MessageNotFound as exc:
            raise _message_not_found(leaf_id) from exc

    def _require_orchestration(self) -> OrchestrationService:
        if self.orchestration is None:  # pragma: no cover - programming error
            raise OrchestrationError(
                "INTERNAL_ERROR", "Conversation turns need an orchestration service."
            )
        return self.orchestration

    def _reject_if_busy(self, conversation_id: str) -> None:
        if conversation_id in self._active:
            raise OrchestrationError(
                "CONVERSATION_BUSY",
                "A turn is already in progress for this conversation.",
                {"conversation_id": conversation_id},
            )


def _clean_title(text: str, max_chars: int) -> str:
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_chars:
        return collapsed
    return collapsed[: max_chars - 1].rstrip() + "…"


def _not_found(conversation_id: str) -> OrchestrationError:
    return OrchestrationError(
        "CONVERSATION_NOT_FOUND",
        "Conversation was not found.",
        {"conversation_id": conversation_id},
    )


def _message_not_found(message_id: str) -> OrchestrationError:
    return OrchestrationError(
        "CONVERSATION_MESSAGE_NOT_FOUND",
        "Conversation message was not found.",
        {"message_id": message_id},
    )


def _markdown(conversation: Conversation, messages: list[StoredMessage]) -> str:
    lines = [f"# {conversation.title or 'Untitled conversation'}", ""]
    lines.append(f"- Conversation: `{conversation.conversation_id}`")
    lines.append(f"- Created: {conversation.created_at}")
    lines.append("- Branch: active")
    lines.append("")
    for message in messages:
        heading = "User" if message.role == "user" else "Assistant"
        details = []
        if message.role == "assistant" and message.model_alias:
            details.append(message.model_alias)
        if message.status != "complete":
            details.append(message.status)
        suffix = f" ({', '.join(details)})" if details else ""
        lines.append(f"## {heading}{suffix}")
        lines.append("")
        lines.append(message.content if message.content else "_(no content)_")
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"

from __future__ import annotations

import json
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Path, Query, Request
from starlette.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse

from einheri.api.errors import request_id
from einheri.api.schemas import (
    CloudPreviewResponse,
    ConversationCloudPreviewRequest,
    ConversationCreateRequest,
    ConversationMessageCreateRequest,
    ConversationTurnOptions,
    ConversationUpdateRequest,
)
from einheri.orchestration.conversations import ConversationService, ConversationTurn
from einheri.orchestration.service import OrchestrationError
from einheri.storage.workspace import WorkspaceRepository

# The app-wide request boundary middleware (einheri.api.boundary) covers these routes.
router = APIRouter(prefix="/v1/conversations")

ConversationId = Annotated[str, Path(min_length=1, max_length=64)]
MessageId = Annotated[str, Path(min_length=1, max_length=64)]


async def get_conversation_service_dependency() -> ConversationService | None:
    raise RuntimeError("conversation service dependency was not configured")


async def _enabled_service(
    service: Annotated[ConversationService | None, Depends(get_conversation_service_dependency)],
) -> ConversationService:
    if service is None:
        raise OrchestrationError(
            "CONVERSATIONS_DISABLED",
            "Conversation persistence is disabled (EINHERI_CONVERSATIONS_ENABLED=false).",
        )
    return service


Service = Annotated[ConversationService, Depends(_enabled_service)]


@router.post("")
async def create_conversation(body: ConversationCreateRequest, service: Service) -> dict[str, Any]:
    workspace_id = None
    if body.workspace is not None:
        try:
            workspace = WorkspaceRepository(service.settings.storage.database_path).get_workspace(
                body.workspace
            )
        except KeyError as exc:
            raise OrchestrationError("INVALID_REQUEST", "Workspace was not found.") from exc
        workspace_id = workspace.workspace_id
    conversation = service.create(
        title=body.title,
        workspace_id=workspace_id,
        model_alias=body.model_alias,
    )
    return _conversation(service, conversation)


@router.get("")
async def list_conversations(
    service: Service,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    archived: bool = False,
) -> dict[str, Any]:
    items, next_cursor = service.list(limit=limit, cursor=cursor, archived=archived)
    return {
        "conversations": [_conversation(service, item) for item in items],
        "next_cursor": next_cursor,
    }


@router.delete("")
async def delete_all_conversations(
    service: Service,
    confirm: Annotated[str | None, Query(max_length=32)] = None,
) -> dict[str, Any]:
    if confirm != "delete-all":
        raise OrchestrationError(
            "INVALID_REQUEST",
            "Deleting every conversation requires confirm=delete-all.",
        )
    return {"deleted": service.delete_all()}


@router.get("/{conversation_id}")
async def get_conversation(conversation_id: ConversationId, service: Service) -> dict[str, Any]:
    return _conversation(service, service.get(conversation_id))


@router.patch("/{conversation_id}")
async def update_conversation(
    conversation_id: ConversationId,
    body: ConversationUpdateRequest,
    service: Service,
) -> dict[str, Any]:
    conversation = service.update(
        conversation_id,
        title=body.title,
        pinned=body.pinned,
        archived=body.archived,
        model_alias=body.model_alias,
        clear_model_alias=body.clear_model_alias,
        active_leaf_id=body.active_leaf_id,
    )
    return _conversation(service, conversation)


@router.delete("/{conversation_id}", status_code=204)
async def delete_conversation(conversation_id: ConversationId, service: Service) -> Response:
    service.delete(conversation_id)
    return Response(status_code=204)


@router.get("/{conversation_id}/messages")
async def list_messages(conversation_id: ConversationId, service: Service) -> dict[str, Any]:
    return {
        "conversation_id": conversation_id,
        "messages": [message.to_dict() for message in service.messages(conversation_id)],
    }


@router.post("/{conversation_id}/messages")
async def post_message(
    request: Request,
    conversation_id: ConversationId,
    body: ConversationMessageCreateRequest,
    service: Service,
) -> StreamingResponse:
    _require_browser_scope(request, body)
    turn = service.start_turn(
        conversation_id,
        _options(body),
        content=body.content,
        edit_of=body.edit_of,
        request_id=request_id(request),
    )
    return _stream(turn)


@router.post("/{conversation_id}/messages/{message_id}/regenerate")
async def regenerate_message(
    request: Request,
    conversation_id: ConversationId,
    message_id: MessageId,
    body: ConversationTurnOptions,
    service: Service,
) -> StreamingResponse:
    turn = service.start_turn(
        conversation_id,
        body,
        regenerate=message_id,
        request_id=request_id(request),
    )
    return _stream(turn)


@router.post("/{conversation_id}/cancel")
async def cancel_turn(conversation_id: ConversationId, service: Service) -> dict[str, Any]:
    service.get(conversation_id)
    return {"conversation_id": conversation_id, "cancelled": service.cancel(conversation_id)}


@router.post("/{conversation_id}/cloud-preview", response_model=CloudPreviewResponse)
async def conversation_cloud_preview(
    conversation_id: ConversationId,
    body: ConversationCloudPreviewRequest,
    service: Service,
) -> CloudPreviewResponse:
    return await service.cloud_preview(conversation_id, _options(body), content=body.content)


@router.get("/{conversation_id}/export")
async def export_conversation(
    conversation_id: ConversationId,
    service: Service,
    format: Annotated[str, Query(pattern="^(json|markdown)$")] = "json",
) -> Response:
    exported = service.export(conversation_id, format)
    filename = f"einheri-conversation-{conversation_id}"
    if isinstance(exported, str):
        return PlainTextResponse(
            exported,
            media_type="text/markdown; charset=utf-8",
            headers={"content-disposition": f'attachment; filename="{filename}.md"'},
        )
    return JSONResponse(
        exported,
        headers={"content-disposition": f'attachment; filename="{filename}.json"'},
    )


# Authority fields a WebUI browser session may not set in 8B (cloud consent, tools and
# knowledge UIs arrive in 8C). Values are the defaults that are allowed.
BROWSER_AUTHORITY_DEFAULTS: dict[str, Any] = {
    "execution_mode": "local_only",
    "allow_cloud": False,
    "allow_knowledge_cloud": False,
    "tools_enabled": False,
    "allow_mutations": False,
    "knowledge": None,
}


def _require_browser_scope(request: Request, body: ConversationTurnOptions) -> None:
    if getattr(request.state, "browser_session", None) is None:
        return
    for name, allowed in BROWSER_AUTHORITY_DEFAULTS.items():
        if getattr(body, name) != allowed:
            raise OrchestrationError(
                "REQUEST_BOUNDARY_REJECTED",
                f"The WebUI cannot set {name} yet.",
                {"check": "browser_scope", "field": name},
            )


def _options(body: ConversationTurnOptions) -> ConversationTurnOptions:
    # Rebuild from explicitly set fields so "was temperature set?" survives.
    fields = set(ConversationTurnOptions.model_fields)
    return ConversationTurnOptions(
        **{key: getattr(body, key) for key in body.model_fields_set if key in fields}
    )


def _conversation(service: ConversationService, conversation) -> dict[str, Any]:
    data = conversation.to_dict()
    data["busy"] = service.is_busy(conversation.conversation_id)
    return data


def _stream(turn: ConversationTurn) -> StreamingResponse:
    async def events():
        try:
            async for event in turn.events():
                yield _sse(event)
        finally:
            # A disconnected client cancels its turn; the partial reply is kept.
            if not turn.finished.is_set():
                turn.cancel()

    return StreamingResponse(events(), media_type="text/event-stream")


def _sse(payload: dict) -> str:
    event_name = payload.get("event")
    prefix = f"event: {event_name}\n" if isinstance(event_name, str) else ""
    return f"{prefix}data: {json.dumps(payload, default=str, separators=(',', ':'))}\n\n"

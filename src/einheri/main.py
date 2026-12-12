from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from starlette.responses import Response

from einheri.api.boundary import boundary_violation
from einheri.api.errors import (
    error_response,
    orchestration_exception_handler,
    validation_exception_handler,
)
from einheri.api.routes_chat import get_service_dependency
from einheri.api.routes_chat import router as chat_router
from einheri.api.routes_conversations import get_conversation_service_dependency
from einheri.api.routes_conversations import router as conversations_router
from einheri.api.routes_health import (
    get_cloud_provider_dependency,
    get_metrics_service_dependency,
    get_provider_dependency,
    get_settings_dependency,
)
from einheri.api.routes_health import (
    router as health_router,
)
from einheri.api.routes_knowledge import get_knowledge_service_dependency
from einheri.api.routes_knowledge import router as knowledge_router
from einheri.api.routes_tools import get_tool_service_dependency
from einheri.api.routes_tools import router as tools_router
from einheri.api.routes_workspaces import (
    get_workspace_knowledge_dependency,
    get_workspace_settings_dependency,
)
from einheri.api.routes_workspaces import router as workspace_router
from einheri.config import SERVICE_NAME, get_settings
from einheri.knowledge.service import KnowledgeService
from einheri.logging import configure_logging
from einheri.mcp_gateway.session_manager import McpSessionManager
from einheri.mcp_gateway.tools import close_mcp_runtime_sessions, import_mcp_tools
from einheri.orchestration.conversations import ConversationService
from einheri.orchestration.service import OrchestrationError, OrchestrationService
from einheri.providers.litellm import LiteLLMProvider
from einheri.providers.ollama import OllamaProvider
from einheri.storage.conversations import ConversationRepository
from einheri.storage.knowledge import KnowledgeRepository
from einheri.storage.repository import TelemetryRepository
from einheri.storage.tools import ToolApprovalRepository, ToolExecutionRepository
from einheri.storage.workspace import WorkspaceRepository
from einheri.tools.builtins import build_tool_registry
from einheri.tools.executor import ToolExecutor
from einheri.tools.policy import ToolPolicy
from einheri.version import get_version


def create_app() -> FastAPI:
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings = get_settings()
        configure_logging(settings.log_level)
        provider = OllamaProvider(str(settings.ollama.base_url), settings.ollama.timeout_seconds)
        cloud_provider = None
        if settings.profile == "hybrid" and settings.cloud.enabled:
            cloud_provider = LiteLLMProvider(
                str(settings.cloud.gateway_url),
                settings.cloud.gateway_key or "",
                settings.cloud.gateway_timeout_seconds,
            )
        telemetry = TelemetryRepository(
            settings.storage.database_path, settings.storage.log_content
        )
        knowledge_service = KnowledgeService(
            settings,
            KnowledgeRepository(settings.storage.database_path),
            provider,
        )
        registry = build_tool_registry(
            settings,
            WorkspaceRepository(settings.storage.database_path),
            knowledge_service,
            provider,
        )
        mcp_session_manager = McpSessionManager(settings)
        await import_mcp_tools(settings, registry, mcp_session_manager)
        tool_executor = ToolExecutor(
            registry,
            ToolPolicy(),
            ToolExecutionRepository(settings.storage.database_path),
            ToolApprovalRepository(settings.storage.database_path),
            timeout_seconds=settings.tools.timeout_seconds,
            result_max_chars=settings.tools.result_max_chars,
            approval_ttl_seconds=settings.tools.approval_ttl_seconds,
            max_concurrent_calls=settings.operations.max_concurrent_tool_requests,
        )
        service = OrchestrationService(
            settings,
            provider,
            telemetry,
            cloud_provider,
            knowledge_service,
            tool_executor,
            mcp_session_manager=mcp_session_manager,
        )
        app.state.settings = settings
        app.state.provider = provider
        app.state.cloud_provider = cloud_provider
        app.state.service = service
        app.state.conversations = _conversation_service(settings, service)
        app.state.knowledge_service = knowledge_service
        app.state.mcp_session_manager = mcp_session_manager
        yield
        await mcp_session_manager.close()
        await close_mcp_runtime_sessions()
        await provider.close()
        if cloud_provider is not None:
            await cloud_provider.close()

    api = FastAPI(title="Einheri", version=get_version(), lifespan=lifespan)
    _install_routes(api)
    return api


def create_test_app(settings, provider, cloud_provider=None) -> FastAPI:
    api = FastAPI(title="Einheri", version=get_version())
    telemetry = TelemetryRepository(settings.storage.database_path, settings.storage.log_content)
    api.state.settings = settings
    api.state.provider = provider
    api.state.cloud_provider = cloud_provider
    knowledge_service = KnowledgeService(
        settings,
        KnowledgeRepository(settings.storage.database_path),
        provider,
    )
    tool_executor = ToolExecutor(
        build_tool_registry(
            settings,
            WorkspaceRepository(settings.storage.database_path),
            knowledge_service,
            provider,
        ),
        ToolPolicy(),
        ToolExecutionRepository(settings.storage.database_path),
        ToolApprovalRepository(settings.storage.database_path),
        timeout_seconds=settings.tools.timeout_seconds,
        result_max_chars=settings.tools.result_max_chars,
        approval_ttl_seconds=settings.tools.approval_ttl_seconds,
        max_concurrent_calls=settings.operations.max_concurrent_tool_requests,
    )
    api.state.service = OrchestrationService(
        settings,
        provider,
        telemetry,
        cloud_provider,
        knowledge_service,
        tool_executor,
    )
    api.state.knowledge_service = knowledge_service
    api.state.conversations = _conversation_service(settings, api.state.service)
    _install_routes(api)
    return api


def _conversation_service(
    settings,
    service: OrchestrationService,
) -> ConversationService | None:
    if not settings.conversations.enabled:
        return None
    return ConversationService(
        settings,
        ConversationRepository(settings.storage.database_path),
        service,
    )


def _install_routes(api: FastAPI) -> None:
    @api.middleware("http")
    async def request_boundaries(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ):
        request.state.request_id = request.headers.get("x-request-id") or str(uuid4())
        settings = (
            request.app.state.settings if hasattr(request.app.state, "settings") else get_settings()
        )
        violation = boundary_violation(request.method, request.headers, settings)
        if violation is not None:
            return error_response(
                code=violation.code,
                message=violation.message,
                request_id_value=request.state.request_id,
                details=violation.details,
            )
        content_length = request.headers.get("content-length")
        if content_length and int(content_length) > settings.limits.max_body_bytes:
            return error_response(
                code="INVALID_REQUEST",
                message="Request body is too large.",
                request_id_value=request.state.request_id,
            )
        return await call_next(request)

    async def _settings(request: Request):
        return request.app.state.settings

    async def _provider(request: Request):
        return request.app.state.provider

    async def _cloud_provider(request: Request):
        return request.app.state.cloud_provider

    async def _service(request: Request):
        return request.app.state.service

    async def _knowledge_service(request: Request):
        return request.app.state.knowledge_service

    async def _conversations(request: Request):
        return getattr(request.app.state, "conversations", None)

    api.dependency_overrides[get_settings_dependency] = _settings
    api.dependency_overrides[get_provider_dependency] = _provider
    api.dependency_overrides[get_cloud_provider_dependency] = _cloud_provider
    api.dependency_overrides[get_metrics_service_dependency] = _service
    api.dependency_overrides[get_service_dependency] = _service
    api.dependency_overrides[get_tool_service_dependency] = _service
    api.dependency_overrides[get_knowledge_service_dependency] = _knowledge_service
    api.dependency_overrides[get_workspace_settings_dependency] = _settings
    api.dependency_overrides[get_workspace_knowledge_dependency] = _knowledge_service
    api.dependency_overrides[get_conversation_service_dependency] = _conversations
    api.add_exception_handler(OrchestrationError, orchestration_exception_handler)
    api.add_exception_handler(RequestValidationError, validation_exception_handler)
    api.include_router(health_router)
    api.include_router(chat_router)
    api.include_router(knowledge_router)
    api.include_router(workspace_router)
    api.include_router(tools_router)
    api.include_router(conversations_router)

    @api.get("/internal/ai/healthz")
    async def internal_healthz() -> dict[str, str]:
        return {"status": "ok", "service": SERVICE_NAME}


app = create_app()

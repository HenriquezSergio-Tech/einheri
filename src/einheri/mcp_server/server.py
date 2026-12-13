from __future__ import annotations

import ipaddress
import sys
from dataclasses import dataclass

import anyio
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.settings import AuthSettings
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from einheri.config import Settings
from einheri.knowledge.service import KnowledgeService
from einheri.mcp_server.adapter import build_mcp_tool
from einheri.mcp_server.auth import (
    McpServerAuthConfigError,
    build_token_verifier,
    current_client_identity,
)
from einheri.mcp_server.authorization import McpClientAuthorizationService
from einheri.mcp_server.exports import McpServerExportService
from einheri.providers.ollama import OllamaProvider
from einheri.storage.knowledge import KnowledgeRepository
from einheri.storage.mcp_server import (
    McpServerExportRepository,
    McpServerGrantRepository,
    McpServerPrincipalRepository,
)
from einheri.storage.tools import ToolApprovalRepository, ToolExecutionRepository
from einheri.storage.workspace import Workspace, WorkspaceRepository
from einheri.tools.builtins import build_tool_registry
from einheri.tools.executor import ToolExecutor
from einheri.tools.policy import ToolPolicy
from einheri.tools.registry import ToolRegistry


@dataclass
class McpServerRuntime:
    server: MCPServer
    provider: OllamaProvider
    workspace: Workspace
    registry: ToolRegistry
    executor: ToolExecutor

    async def close(self) -> None:
        await self.provider.close()


class McpServerHttpConfigError(ValueError):
    pass


def build_native_registry(settings: Settings) -> tuple[ToolRegistry, OllamaProvider]:
    provider = OllamaProvider(str(settings.ollama.base_url), settings.ollama.timeout_seconds)
    knowledge = KnowledgeService(
        settings,
        KnowledgeRepository(settings.storage.database_path),
        provider,
    )
    registry = build_tool_registry(
        settings,
        WorkspaceRepository(settings.storage.database_path),
        knowledge,
        provider,
    )
    return registry, provider


def build_runtime(
    settings: Settings,
    workspace_ref: str,
    *,
    transport: str = "stdio",
    auth_settings: AuthSettings | None = None,
    max_concurrent_tool_calls: int | None = None,
) -> McpServerRuntime:
    workspace = WorkspaceRepository(settings.storage.database_path).get_workspace(workspace_ref)
    registry, provider = build_native_registry(settings)
    executor = ToolExecutor(
        registry,
        ToolPolicy(),
        ToolExecutionRepository(settings.storage.database_path),
        ToolApprovalRepository(settings.storage.database_path),
        timeout_seconds=settings.tools.timeout_seconds,
        result_max_chars=settings.tools.result_max_chars,
        approval_ttl_seconds=settings.tools.approval_ttl_seconds,
    )
    export_service = McpServerExportService(
        McpServerExportRepository(settings.storage.database_path),
        registry,
    )
    authorization_service = (
        McpClientAuthorizationService(
            McpServerPrincipalRepository(settings.storage.database_path),
            McpServerGrantRepository(settings.storage.database_path),
            McpServerExportRepository(settings.storage.database_path),
            ToolExecutionRepository(settings.storage.database_path),
            registry,
        )
        if transport == "streamable_http"
        else None
    )
    token_verifier = build_token_verifier(settings) if auth_settings else None
    server = MCPServer(
        "einheri-mcp-server",
        auth=auth_settings,
        token_verifier=token_verifier,
    )
    concurrency_limiter = (
        anyio.Semaphore(max_concurrent_tool_calls) if max_concurrent_tool_calls else None
    )
    for definition in export_service.exported_definitions():
        tool = build_mcp_tool(
            definition,
            executor,
            workspace,
            transport=transport,
            concurrency_limiter=concurrency_limiter,
            authorization_service=authorization_service,
        )
        # The SDK owns stdio framing; Einheri supplies a prebuilt tool to preserve its schema.
        server._tool_manager._tools[tool.name] = tool
    if authorization_service is not None:
        _install_http_list_filter(server, authorization_service)
    return McpServerRuntime(
        server=server,
        provider=provider,
        workspace=workspace,
        registry=registry,
        executor=executor,
    )


def _install_http_list_filter(
    server: MCPServer,
    authorization_service: McpClientAuthorizationService,
) -> None:
    original_list_tools = server.list_tools

    async def list_tools():
        identity = current_client_identity(get_access_token())
        allowed = {
            definition.spec.name
            for definition in authorization_service.effective_definitions(identity)
        }
        tools = await original_list_tools()
        return [tool for tool in tools if tool.name in allowed]

    server.list_tools = list_tools


def run_stdio(settings: Settings, workspace_ref: str) -> None:
    runtime = build_runtime(settings, workspace_ref, transport="stdio")
    try:
        anyio.run(runtime.server.run_stdio_async, backend="asyncio")
    finally:
        anyio.run(runtime.close)


def run_streamable_http(
    settings: Settings,
    workspace_ref: str,
    *,
    host: str,
    port: int,
    allow_remote: bool = False,
) -> None:
    validate_http_bind(settings, host, allow_remote=allow_remote)
    auth_settings = _auth_settings(settings)
    transport_security = _transport_security(settings, host, port)
    runtime = build_runtime(
        settings,
        workspace_ref,
        transport="streamable_http",
        auth_settings=auth_settings,
        max_concurrent_tool_calls=settings.mcp_server_auth.max_concurrent_tool_calls,
    )
    try:
        print(
            _startup_line(settings, host, port, auth_settings is not None, allow_remote),
            file=sys.stderr,
            flush=True,
        )

        async def serve() -> None:
            await runtime.server.run_streamable_http_async(
                host=host,
                port=port,
                streamable_http_path="/mcp",
                json_response=True,
                stateless_http=True,
                max_request_body_size=settings.mcp_server_auth.max_request_body_bytes,
                transport_security=transport_security,
            )

        anyio.run(serve, backend="asyncio")
    finally:
        anyio.run(runtime.close)


def streamable_http_app(settings: Settings, workspace_ref: str, *, host: str, port: int):
    auth_settings = _auth_settings(settings)
    transport_security = _transport_security(settings, host, port)
    runtime = build_runtime(
        settings,
        workspace_ref,
        transport="streamable_http",
        auth_settings=auth_settings,
        max_concurrent_tool_calls=settings.mcp_server_auth.max_concurrent_tool_calls,
    )
    return runtime.server.streamable_http_app(
        streamable_http_path="/mcp",
        json_response=True,
        stateless_http=True,
        max_request_body_size=settings.mcp_server_auth.max_request_body_bytes,
        transport_security=transport_security,
        host=host,
    )


def validate_http_bind(settings: Settings, host: str, *, allow_remote: bool) -> None:
    remote = not _is_loopback(host)
    if not remote:
        return
    if not settings.mcp_server_auth.enabled:
        raise McpServerHttpConfigError("MCP_SERVER_REMOTE_BIND_REQUIRES_AUTH")
    if not allow_remote:
        raise McpServerHttpConfigError("MCP_SERVER_REMOTE_BIND_REQUIRES_ALLOW_REMOTE")
    if settings.mcp_server_auth.verifier_mode != "jwks":
        raise McpServerHttpConfigError("MCP_REMOTE_VERIFIER_NOT_PRODUCTION")
    build_token_verifier(settings)


def _auth_settings(settings: Settings) -> AuthSettings | None:
    auth = settings.mcp_server_auth
    if not auth.enabled:
        return None
    try:
        build_token_verifier(settings)
    except McpServerAuthConfigError:
        raise
    return AuthSettings(
        issuer_url=auth.issuer_url,
        resource_server_url=auth.resource_url,
        required_scopes=auth.required_scopes,
    )


def _transport_security(settings: Settings, host: str, port: int) -> TransportSecuritySettings:
    configured_hosts = settings.mcp_server_auth.allowed_hosts
    configured_origins = settings.mcp_server_auth.allowed_origins
    allowed_hosts = list(configured_hosts or _default_allowed_hosts(host, port))
    allowed_origins = list(configured_origins or _default_allowed_origins(host, port))
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=allowed_hosts,
        allowed_origins=allowed_origins,
    )


def _default_allowed_hosts(host: str, port: int) -> list[str]:
    if host in {"127.0.0.1", "localhost", "::1"}:
        return ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    return [f"{host}:{port}"]


def _default_allowed_origins(host: str, port: int) -> list[str]:
    if host in {"127.0.0.1", "localhost", "::1"}:
        # The exact bound port only: a wildcard would admit any local web app.
        return [f"http://127.0.0.1:{port}", f"http://localhost:{port}", f"http://[::1]:{port}"]
    return [f"https://{host}:{port}"]


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback


def _startup_line(
    settings: Settings,
    host: str,
    port: int,
    auth_enabled: bool,
    allow_remote: bool,
) -> str:
    tls_note = "tls=external-required" if not _is_loopback(host) else "tls=dev-loopback"
    scopes = ",".join(settings.mcp_server_auth.required_scopes)
    return (
        f"transport=streamable_http path=/mcp host={host} port={port} "
        f"stateless=true json_response=true auth={str(auth_enabled).lower()} "
        f"verifier={settings.mcp_server_auth.verifier_mode} "
        f"allow_remote={str(allow_remote).lower()} scopes={scopes} {tls_note}"
    )

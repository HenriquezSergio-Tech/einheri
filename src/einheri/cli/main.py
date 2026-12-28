from __future__ import annotations

import asyncio
import hashlib
import json
import os
import platform
import socket
import subprocess
import time
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Annotated
from urllib.parse import urlparse

import typer
from pydantic import ValidationError

from einheri.api.schemas import ChatMessage, ChatRequest, ChatResponse, KnowledgeRequest
from einheri.config import OfflinePolicyViolation, Settings, load_settings
from einheri.git_inspection import GitAdapter
from einheri.orchestration.router import DeterministicRouter
from einheri.orchestration.service import OrchestrationError, OrchestrationService
from einheri.paths import default_paths
from einheri.security.workspace_paths import WorkspacePathPolicy
from einheri.storage.database import check_writable
from einheri.storage.knowledge import KnowledgeRepository
from einheri.storage.mcp_server import (
    McpServerExportRepository,
    McpServerGrantRepository,
    McpServerPrincipalRepository,
)
from einheri.storage.repository import BudgetRepository, TelemetryRepository
from einheri.storage.tools import ToolApprovalRepository, ToolExecutionRepository
from einheri.storage.workspace import Workspace, WorkspaceRepository
from einheri.tools.executor import ToolExecutor
from einheri.tools.models import MutationPreview, ToolExecutionContext, ToolInvocation
from einheri.tools.policy import ToolPolicy
from einheri.version import get_version

app = typer.Typer(help="Einheri local-first CLI.")
knowledge_app = typer.Typer(help="Project-scoped local knowledge commands.")
workspace_app = typer.Typer(help="Workspace registration commands.")
tools_app = typer.Typer(help="Controlled read-only tool commands.")
approvals_app = typer.Typer(help="Durable mutation approval records.")
inspect_app = typer.Typer(help="Deterministic read-only inspection commands.")
git_app = typer.Typer(help="Read-only Git inspection commands.")
perf_app = typer.Typer(help="AI performance diagnostics and baselines.")
mcp_app = typer.Typer(help="Local stdio MCP server commands.")
mcp_server_app = typer.Typer(help="Einheri inbound MCP server export commands.")
mcp_server_clients_app = typer.Typer(help="Einheri local MCP principal policies.")
mcp_server_grants_app = typer.Typer(help="Einheri local MCP capability grants.")
mcp_env_ref_app = typer.Typer(help="MCP environment reference commands.")
migrate_app = typer.Typer(help="SQLite schema migration commands.")
backup_app = typer.Typer(help="Application state backup and restore commands.")
service_app = typer.Typer(help="User service deployment helpers.")
conversations_app = typer.Typer(help="Stored conversation history (used by `ein chat`).")
app.add_typer(knowledge_app, name="knowledge")
app.add_typer(workspace_app, name="workspace")
app.add_typer(tools_app, name="tools")
app.add_typer(approvals_app, name="approvals")
app.add_typer(inspect_app, name="inspect")
app.add_typer(git_app, name="git")
app.add_typer(perf_app, name="perf")
app.add_typer(mcp_app, name="mcp")
app.add_typer(mcp_server_app, name="mcp-server")
mcp_server_app.add_typer(mcp_server_clients_app, name="clients")
mcp_server_app.add_typer(mcp_server_grants_app, name="grants")
mcp_app.add_typer(mcp_env_ref_app, name="env-ref")
app.add_typer(migrate_app, name="migrate")
app.add_typer(backup_app, name="backup")
app.add_typer(service_app, name="service")
app.add_typer(conversations_app, name="conversations")

INTERACTIVE_GROUNDED_TOP_K = 3
INTERACTIVE_GROUNDED_CONTEXT_CHARS = 4000
INTERACTIVE_GROUNDED_MAX_CHUNKS_PER_SOURCE = 1
INTERACTIVE_GROUNDED_MAX_TOKENS = 384
PLAIN_LOCAL_MAX_TOKENS = 256
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"einheri {get_version()}")
        raise typer.Exit()


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            callback=_version_callback,
            is_eager=True,
            help="Show the Einheri package version and exit.",
        ),
    ] = False,
) -> None:
    """Einheri local-first CLI."""
    _ = version


def _print_inference_timeout_guidance(
    exc: OrchestrationError,
    *,
    grounded: bool,
    tools_enabled: bool,
) -> None:
    if tools_enabled:
        typer.echo("Tool-assisted local inference timed out.", err=True)
    elif grounded:
        typer.echo("Grounded local inference timed out.", err=True)
    else:
        typer.echo("Local inference timed out.", err=True)
    if grounded and exc.details.get("evidence_selected") is not None:
        typer.echo(
            "Evidence: "
            f"{exc.details.get('evidence_selected')} chunks, "
            f"{exc.details.get('context_chars')} chars",
            err=True,
        )
    if grounded:
        typer.echo(
            "Try: --knowledge-top-k 3 --knowledge-context-chars 4500 --max-tokens 256",
            err=True,
        )
    else:
        typer.echo("Try: --max-tokens 160", err=True)


async def _service(
    settings: Settings,
    *,
    include_knowledge: bool = True,
    include_tools: bool = True,
) -> tuple[OrchestrationService, object]:
    from einheri.knowledge.service import KnowledgeService
    from einheri.providers.litellm import LiteLLMProvider
    from einheri.providers.ollama import OllamaProvider

    provider = OllamaProvider(str(settings.ollama.base_url), settings.ollama.timeout_seconds)
    cloud_provider = None
    if settings.profile == "hybrid" and settings.cloud.enabled:
        cloud_provider = LiteLLMProvider(
            str(settings.cloud.gateway_url),
            settings.cloud.gateway_key or "",
            settings.cloud.gateway_timeout_seconds,
        )
    telemetry = TelemetryRepository(settings.storage.database_path, settings.storage.log_content)
    knowledge_service = (
        KnowledgeService(
            settings,
            KnowledgeRepository(settings.storage.database_path),
            provider,
        )
        if include_knowledge or include_tools
        else None
    )
    tool_executor = None
    if include_tools:
        from einheri.mcp_gateway.tools import import_mcp_tools
        from einheri.tools.builtins import build_tool_registry

        registry = build_tool_registry(
            settings,
            _workspace_repo(settings),
            knowledge_service,
            provider,
        )
        await import_mcp_tools(settings, registry)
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
    return (
        OrchestrationService(
            settings,
            provider,
            telemetry,
            cloud_provider,
            knowledge_service,
            tool_executor,
            _cli_approval_prompt,
        ),
        provider,
    )


async def _knowledge_service(settings: Settings):
    from einheri.knowledge.service import KnowledgeService
    from einheri.providers.ollama import OllamaProvider

    provider = OllamaProvider(str(settings.ollama.base_url), settings.ollama.timeout_seconds)
    repository = KnowledgeRepository(settings.storage.database_path)
    return KnowledgeService(settings, repository, provider), provider


def _new_knowledge_service(settings: Settings):
    from einheri.knowledge.service import KnowledgeService
    from einheri.providers.ollama import OllamaProvider

    provider = OllamaProvider(str(settings.ollama.base_url), settings.ollama.timeout_seconds)
    repository = KnowledgeRepository(settings.storage.database_path)
    return KnowledgeService(settings, repository, provider), provider


async def _tool_executor(settings: Settings):
    from einheri.mcp_gateway.tools import import_mcp_tools
    from einheri.tools.builtins import build_tool_registry

    service, provider = await _knowledge_service(settings)
    registry = build_tool_registry(settings, _workspace_repo(settings), service, provider)
    await import_mcp_tools(settings, registry)
    executor = ToolExecutor(
        registry,
        ToolPolicy(),
        ToolExecutionRepository(settings.storage.database_path),
        ToolApprovalRepository(settings.storage.database_path),
        timeout_seconds=settings.tools.timeout_seconds,
        result_max_chars=settings.tools.result_max_chars,
        approval_ttl_seconds=settings.tools.approval_ttl_seconds,
        max_concurrent_calls=settings.operations.max_concurrent_tool_requests,
    )
    return executor, provider


def _print_json(data: object) -> None:
    typer.echo(json.dumps(data, indent=2, default=str))


def _approval_record_public(record: dict) -> dict:
    metadata = json.loads(record.get("metadata_json") or "{}")
    return {
        "approval_id": record["approval_id"],
        "request_id": record["request_id"],
        "tool_call_id": record["tool_call_id"],
        "workspace_id": record["workspace_id"],
        "tool_name": record["tool_name"],
        "risk": record["risk"],
        "state": record["state"],
        "created_at": record["created_at"],
        "expires_at": record["expires_at"],
        "decided_at": record["decided_at"],
        "consumed_at": record["consumed_at"],
        "path": metadata.get("path"),
        "before_sha256": metadata.get("before_sha256"),
        "after_sha256": metadata.get("after_sha256"),
        "added_lines": metadata.get("added_lines"),
        "removed_lines": metadata.get("removed_lines"),
        "operation_count": metadata.get("operation_count"),
        "invocation_hash": record["invocation_hash"],
        "preview_hash": record["preview_hash"],
        "precondition_hash": record["precondition_hash"],
    }


async def _cli_approval_prompt(preview: MutationPreview, approval_id: str) -> bool:
    typer.echo("", err=True)
    typer.echo(f"Tool: {preview.tool_name}", err=True)
    typer.echo("Risk: MUTATING", err=True)
    typer.echo(f"Approval: {approval_id}", err=True)
    typer.echo(f"Workspace: {preview.workspace_id}", err=True)
    typer.echo(f"Path: {preview.path}", err=True)
    typer.echo("", err=True)
    typer.echo("Changes:", err=True)
    typer.echo(f"  +{preview.added_lines}", err=True)
    typer.echo(f"  -{preview.removed_lines}", err=True)
    typer.echo("", err=True)
    typer.echo(f"Before SHA256: {preview.before_sha256}", err=True)
    typer.echo(f"After SHA256:  {preview.after_sha256}", err=True)
    typer.echo(f"Preview hash:  {preview.preview_hash}", err=True)
    typer.echo("", err=True)
    typer.echo(preview.diff, err=True)
    if not os.isatty(0):
        typer.echo("Approval required, but stdin is not interactive. Denying.", err=True)
        return False
    answer = input("Approve this exact mutation? [y/N] ")
    return answer.strip().lower() in {"y", "yes"}


def _response_metrics(response) -> dict:
    return {
        "success": True,
        "provider": response.provider,
        "model_alias": response.model_alias,
        "model": response.model,
        "finish_reason": response.finish_reason,
        "usage": response.usage.model_dump(),
        "timing": response.timing.model_dump(),
        "knowledge": {
            "used": response.knowledge.used,
            "retrieval_mode": response.knowledge.retrieval_mode,
            "evidence_available": response.knowledge.evidence_available,
            "evidence_selected": response.knowledge.evidence_selected,
            "context_chars": response.knowledge.context_chars,
            "context_truncated": response.knowledge.context_truncated,
            "retrieval_latency_ms": response.knowledge.retrieval_latency_ms,
            "citations": [
                {
                    "id": citation.id,
                    "display_name": citation.display_name,
                    "start_line": citation.start_line,
                    "end_line": citation.end_line,
                    "retrieval_method": citation.retrieval_method,
                    "score": citation.score,
                }
                for citation in response.knowledge.citations
            ],
        },
    }


def _workspace_repo(settings: Settings) -> WorkspaceRepository:
    return WorkspaceRepository(settings.storage.database_path)


def _loopback_host(host: str) -> bool:
    return host in LOOPBACK_HOSTS


def _preflight_bind(host: str, port: int) -> str | None:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind((host, port))
    except OSError as exc:
        return str(exc)
    return None


def _invocation_cwd(explicit: str | None = None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    if value := os.environ.get("EINHERI_INVOKE_CWD"):
        return Path(value).expanduser().resolve()
    return Path.cwd().resolve()


def _git_root(path: Path) -> Path:
    try:
        result = subprocess.run(
            ["git", "-C", str(path), "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (subprocess.CalledProcessError, FileNotFoundError):
        return path
    clean = result.stdout.strip()
    return Path(clean).resolve() if clean else path


def _workspace_root(path: str | None = None) -> Path:
    return _git_root(_invocation_cwd(path))


def _workspace_name(root: Path, explicit: str | None = None) -> str:
    return (explicit or root.name).strip()


def _collection_name(name: str) -> str:
    return name


def _resolve_workspace(settings: Settings, path: str | None = None) -> Workspace | None:
    repo = _workspace_repo(settings)
    repo.mark_stale_running_interrupted()
    return repo.resolve(_invocation_cwd(path))


def _workspace_path_policy(settings: Settings, root: Path) -> WorkspacePathPolicy:
    return WorkspacePathPolicy.from_patterns(
        root,
        ignore_patterns=settings.knowledge.ignore_patterns,
        secret_patterns=settings.knowledge.secret_patterns,
    )


def _git_adapter(settings: Settings, workspace: Workspace) -> GitAdapter:
    root = Path(workspace.canonical_root).resolve()
    return GitAdapter(root, _workspace_path_policy(settings, root))


def _mcp_server(settings: Settings, name: str):
    for server in settings.mcp.servers:
        if server.name == name:
            return server
    typer.echo("MCP server not configured", err=True)
    raise typer.Exit(1)


def _mcp_config_service(settings: Settings | None = None):
    from einheri.mcp_gateway.configuration import McpConfigurationService

    return McpConfigurationService(settings or load_settings())


def _mcp_server_export_service(
    settings: Settings,
):
    from einheri.mcp_server.exports import McpServerExportService
    from einheri.mcp_server.server import build_native_registry

    registry, provider = build_native_registry(settings)
    return (
        McpServerExportService(
            McpServerExportRepository(settings.storage.database_path),
            registry,
        ),
        provider,
    )


def _mcp_client_authorization_service(
    settings: Settings,
):
    from einheri.mcp_server.authorization import McpClientAuthorizationService
    from einheri.mcp_server.server import build_native_registry

    registry, provider = build_native_registry(settings)
    return (
        McpClientAuthorizationService(
            McpServerPrincipalRepository(settings.storage.database_path),
            McpServerGrantRepository(settings.storage.database_path),
            McpServerExportRepository(settings.storage.database_path),
            ToolExecutionRepository(settings.storage.database_path),
            registry,
        ),
        provider,
    )


def _mcp_error(exc) -> int:
    typer.echo(f"{exc.code}: {exc.message}", err=True)
    return 2


def _mcp_configuration_error_type():
    from einheri.mcp_gateway.configuration import McpConfigurationError

    return McpConfigurationError


def _mcp_export_error_type():
    from einheri.mcp_server.exports import McpServerExportError

    return McpServerExportError


def _mcp_client_authorization_error_type():
    from einheri.mcp_server.authorization import McpClientAuthorizationError

    return McpClientAuthorizationError


def _mcp_http_config_error_type():
    from einheri.mcp_server.server import McpServerHttpConfigError

    return McpServerHttpConfigError


async def _capability_report(
    settings: Settings,
    provider,
    workspace: Workspace | None,
):
    from einheri.capabilities import CapabilityService
    from einheri.knowledge.service import KnowledgeService
    from einheri.mcp_gateway.tools import import_mcp_tools
    from einheri.tools.builtins import build_tool_registry

    knowledge_service = KnowledgeService(
        settings,
        KnowledgeRepository(settings.storage.database_path),
        provider,
    )
    workspace_repo = _workspace_repo(settings)
    registry = build_tool_registry(settings, workspace_repo, knowledge_service, provider)
    await import_mcp_tools(settings, registry)
    service = CapabilityService(settings, provider, workspace_repo, registry)
    return await service.report(workspace)


def _print_capabilities(report) -> None:
    typer.echo(report.service)
    typer.echo("")
    for item in report.capabilities:
        typer.echo(f"{item.name:<22} {item.state}")
        if item.details:
            detail = ", ".join(f"{key}={value}" for key, value in item.details.items())
            typer.echo(f"  {detail}")
        if item.reason:
            typer.echo(f"  {item.reason}")
    if report.workspace:
        typer.echo("")
        typer.echo(f"Workspace              {report.workspace['name']}")
        typer.echo(f"  {report.workspace['canonical_root']}")
    typer.echo("")
    typer.echo("Try:")
    for command in report.commands[:5]:
        typer.echo(f"  {command}")


def _inspect_workspace_data(settings: Settings, workspace: Workspace | None) -> dict:
    if workspace is None:
        return {
            "workspace": None,
            "caller_cwd": _invocation_cwd().as_posix(),
            "tools_available": [],
        }
    workspace_status = _workspace_repo(settings).status(workspace.workspace_id)
    service, provider = _new_knowledge_service(settings)
    try:
        from einheri.mcp_gateway.tools import import_mcp_tools
        from einheri.tools.builtins import build_tool_registry

        registry = build_tool_registry(settings, _workspace_repo(settings), service, provider)
        asyncio.run(import_mcp_tools(settings, registry))
        tools = [spec.name for spec in registry.list()]
    finally:
        asyncio.run(provider.close())
    workspace_status["caller_cwd"] = _invocation_cwd().as_posix()
    workspace_status["tools_available"] = tools
    return workspace_status


def _print_workspace_inspection(data: dict) -> None:
    if data["workspace"] is None:
        typer.echo("workspace: unregistered")
        typer.echo(f"caller cwd: {data['caller_cwd']}")
        return
    workspace = data["workspace"]
    knowledge = data["knowledge"]
    last_run = data["last_run"]
    typer.echo(f"workspace: {workspace['name']}")
    typer.echo(f"root: {workspace['canonical_root']}")
    typer.echo(f"caller cwd: {data['caller_cwd']}")
    typer.echo(f"collection: {knowledge['name']} ({knowledge['collection_id']})")
    typer.echo(f"documents: {knowledge['documents']}")
    typer.echo(f"chunks: {knowledge['chunks']}")
    typer.echo(f"last completed index: {data['last_indexed_at'] or 'never'}")
    if last_run:
        typer.echo(f"last index status: {last_run['status']}")
        typer.echo(f"last index started: {last_run['started_at']}")
        typer.echo(f"last index finished: {last_run['finished_at'] or 'not finished'}")
    typer.echo(f"tools available: {len(data['tools_available'])}")


def _progress_printer() -> Callable[[dict], None]:
    last = {"printed": 0.0}

    def emit(event: dict) -> None:
        now = time.monotonic()
        kind = event.get("event")
        if kind == "scan_started":
            typer.echo("Scanning workspace...", err=True)
            return
        if kind == "scan_completed":
            typer.echo(f"Files discovered: {event.get('files_discovered', 0)}", err=True)
            skipped = event.get("files_skipped", 0)
            if skipped:
                typer.echo(f"Files skipped: {skipped}", err=True)
            return
        if kind == "file_processed" and now - last["printed"] >= 2:
            last["printed"] = now
            typer.echo(
                "Processed: "
                f"{event.get('files_processed', 0)} / {event.get('files_discovered', 0)} "
                f"unchanged={event.get('files_unchanged', 0)} "
                f"changed={event.get('files_changed', 0)} "
                f"chunks={event.get('chunks_created', 0)} "
                f"embedding_batches={event.get('embedding_batches', 0)}",
                err=True,
            )
            return
        if kind == "index_completed":
            typer.echo(
                "Index complete: "
                f"processed={event.get('files_processed', 0)} "
                f"unchanged={event.get('files_unchanged', 0)} "
                f"changed={event.get('files_changed', 0)} "
                f"chunks={event.get('chunks_created', 0)} "
                f"embedding_batches={event.get('embedding_batches', 0)}",
                err=True,
            )

    return emit


async def _run_workspace_index(
    settings: Settings,
    workspace: Workspace,
    *,
    show_progress: bool,
) -> tuple[dict, str]:
    repo = _workspace_repo(settings)
    run = repo.start_run(workspace.workspace_id)
    service, provider = await _knowledge_service(settings)
    terminal_progress = _progress_printer() if show_progress else None

    def progress(event: dict) -> None:
        if terminal_progress is not None:
            terminal_progress(event)
        if event.get("event") in {"scan_completed", "file_processed", "index_completed"}:
            repo.update_run(
                run.run_id,
                files_discovered=int(event.get("files_discovered", 0)),
                files_processed=int(event.get("files_processed", 0)),
                files_unchanged=int(event.get("files_unchanged", 0)),
                files_changed=int(event.get("files_changed", 0)),
                files_skipped=int(event.get("files_skipped", 0)),
                documents_indexed=int(event.get("documents_indexed", 0)),
                documents_deleted=int(event.get("documents_deleted", 0)),
                chunks_created=int(event.get("chunks_created", 0)),
                embedding_batches=int(event.get("embedding_batches", 0)),
            )

    try:
        result = await service.index_path(
            workspace.collection_id,
            workspace.canonical_root,
            progress_callback=progress,
        )
        repo.finish_run(run.run_id, status="completed", result=result)
        return result, "completed"
    except KeyboardInterrupt:
        repo.finish_run(
            run.run_id,
            status="interrupted",
            error_code="INTERRUPTED",
            error_summary="Indexing interrupted by user.",
        )
        raise
    except OrchestrationError as exc:
        repo.finish_run(
            run.run_id,
            status="failed",
            error_code=exc.code,
            error_summary=exc.message,
        )
        raise
    finally:
        await provider.close()


@app.command()
def serve(
    host: Annotated[str | None, typer.Option("--host")] = None,
    port: Annotated[int | None, typer.Option("--port", min=1, max=65535)] = None,
) -> None:
    """Run the foreground Einheri native API server."""
    try:
        settings = load_settings()
    except (ValidationError, OfflinePolicyViolation, ValueError) as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from exc
    bind_host = host or settings.host
    bind_port = port or settings.port
    if not _loopback_host(bind_host):
        typer.echo(
            "refusing non-loopback native API bind in Phase 6B; use 127.0.0.1, localhost, or ::1",
            err=True,
        )
        raise typer.Exit(2)
    paths = default_paths()
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    paths.cache_dir.mkdir(parents=True, exist_ok=True)
    if not check_writable(settings.storage.database_path):
        typer.echo(f"database is not writable: {settings.storage.database_path}", err=True)
        raise typer.Exit(1)
    if bind_error := _preflight_bind(bind_host, bind_port):
        typer.echo(f"port unavailable: {bind_host}:{bind_port} ({bind_error})", err=True)
        raise typer.Exit(1)

    from einheri.webui import WebUIState, login_url
    from einheri.webui.runtime import RuntimeFileError, remove_runtime_file, write_runtime_file

    webui = WebUIState.for_serve() if settings.webui.enabled else None
    runtime_path: Path | None = None
    if webui is not None and webui.secret is not None:
        try:
            runtime_path = write_runtime_file(bind_port, webui.secret)
        except (RuntimeFileError, OSError) as exc:
            typer.echo(f"webui: {exc}", err=True)
            raise typer.Exit(1) from exc
        webui.on_shutdown = partial(remove_runtime_file, runtime_path)

    config_path = Path(os.environ.get("EINHERI_CONFIG", paths.config_file))
    typer.echo(f"service: einheri {get_version()}", err=True)
    typer.echo(f"bind: http://{_url_host(bind_host, bind_port)}", err=True)
    typer.echo(f"profile: {settings.profile}", err=True)
    typer.echo(f"config: {config_path}", err=True)
    typer.echo(f"database: {settings.storage.database_path}", err=True)
    if webui is None:
        typer.echo("webui: disabled (EINHERI_WEBUI_ENABLED=false)", err=True)
    elif not webui.built:
        typer.echo(
            "webui: assets not built; run `npm ci && npm run build` in webui/ to enable /ui/",
            err=True,
        )
    else:
        token = webui.sessions.mint_login_token()
        typer.echo(f"webui: {login_url(_url_host(bind_host, bind_port), token)}", err=True)
        typer.echo("webui: link works once, for 10 minutes; `ein ui` prints a new one", err=True)

    import uvicorn

    from einheri.main import use_webui_for_serve

    use_webui_for_serve(webui)
    try:
        uvicorn.run(
            "einheri.main:create_app",
            factory=True,
            host=bind_host,
            port=bind_port,
            log_level=settings.log_level.lower(),
            # Without a limit, one stuck request blocks shutdown until systemd's
            # TimeoutStopSec (20s, see einheri.systemd) kills the process without cleanup.
            timeout_graceful_shutdown=10,
        )
    finally:
        # Fallback: the app lifespan normally removes it (see WebUIState.on_shutdown).
        if runtime_path is not None:
            remove_runtime_file(runtime_path)


@app.command("ui")
def ui(
    host: Annotated[str | None, typer.Option("--host")] = None,
    port: Annotated[int | None, typer.Option("--port", min=1, max=65535)] = None,
) -> None:
    """Print a fresh one-time WebUI login URL for a running `ein serve`."""
    try:
        settings = load_settings()
    except (ValidationError, OfflinePolicyViolation, ValueError) as exc:
        typer.echo(f"config error: {exc}", err=True)
        raise typer.Exit(2) from exc
    target_host = host or settings.host
    target_port = port or settings.port
    if not _loopback_host(target_host):
        typer.echo("ein ui only reaches a server on 127.0.0.1, localhost or ::1", err=True)
        raise typer.Exit(2)

    import httpx

    from einheri.webui.runtime import RuntimeFileError, read_runtime_file

    try:
        secret = read_runtime_file(target_port)["secret"]
    except RuntimeFileError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(1) from exc
    url = f"http://{_url_host(target_host, target_port)}/ui/api/login-token"
    try:
        response = httpx.post(url, headers={"authorization": f"Bearer {secret}"}, timeout=10)
    except httpx.HTTPError as exc:
        typer.echo(f"error: cannot reach Einheri at {url}: {exc}", err=True)
        raise typer.Exit(1) from exc
    if response.status_code != 200:
        typer.echo(f"error: {_error_message(response)}", err=True)
        raise typer.Exit(1)
    typer.echo(response.json()["login_url"])
    typer.echo("The link works once, for 10 minutes.", err=True)


def _url_host(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def _error_message(response) -> str:
    try:
        error = response.json()["error"]
        return f"{error['code']}: {error['message']}"
    except (ValueError, KeyError, TypeError):
        return f"HTTP {response.status_code}"


@app.command()
def status(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Show local service dependency status."""

    async def run() -> int:
        settings = load_settings()
        from einheri.providers.ollama import OllamaProvider

        provider = OllamaProvider(str(settings.ollama.base_url), settings.ollama.timeout_seconds)
        try:
            health = await provider.health()
            available = {model.name for model in health.models} if health.reachable else set()
            models = [
                {
                    "alias": alias,
                    "provider": "ollama",
                    "model": model,
                    "available": model in available,
                    "enabled": True,
                }
                for alias, model in settings.local_model_aliases.items()
            ]
            workspace = _resolve_workspace(settings)
            workspace_status = (
                _workspace_repo(settings).status(workspace.workspace_id) if workspace else None
            )
            if as_json:
                _print_json(
                    {
                        "service": "einheri",
                        "profile": settings.profile,
                        "ollama": {"reachable": health.reachable},
                        "models": models,
                        "workspace": workspace_status,
                    }
                )
                return 0 if health.reachable else 1
            typer.echo("service: einheri")
            typer.echo(f"profile: {settings.profile}")
            typer.echo(f"ollama: {'reachable' if health.reachable else 'unreachable'}")
            typer.echo(f"database: {settings.storage.database_path}")
            for model in models:
                typer.echo(
                    f"{model['alias']}: {model['model']} "
                    f"({'available' if model['available'] else 'missing'})"
                )
            if workspace_status:
                ws = workspace_status["workspace"]
                knowledge = workspace_status["knowledge"]
                last_run = workspace_status["last_run"]
                typer.echo("workspace:")
                typer.echo(f"  {ws['name']}")
                typer.echo(f"  {ws['canonical_root']}")
                typer.echo("knowledge:")
                typer.echo(f"  documents: {knowledge['documents']}")
                typer.echo(f"  chunks: {knowledge['chunks']}")
                typer.echo(f"  last run: {last_run['status'] if last_run else 'never'}")
                typer.echo(f"  last completed: {workspace_status['last_indexed_at'] or 'never'}")
                if last_run and last_run["status"] != "completed":
                    typer.echo("Index is incomplete. Run `ein index` to reconcile.")
            else:
                typer.echo("workspace: unregistered")
            return 0 if health.reachable else 1
        finally:
            await provider.close()

    raise typer.Exit(asyncio.run(run()))


@migrate_app.command("status")
def migrate_status(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Show SQLite schema migration state."""
    from einheri.storage.database import schema_status

    settings = load_settings()
    data = schema_status(settings.storage.database_path)
    if as_json:
        _print_json(data)
        return
    typer.echo(f"schema_version: {data['schema_version']}")
    typer.echo(f"supported_schema_version: {data['supported_schema_version']}")
    typer.echo(f"status: {data['status']}")
    for item in data["pending"]:
        typer.echo(f"pending: {item['version']} {item['name']}")


@migrate_app.command("apply")
def migrate_apply(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Apply supported SQLite schema migrations."""
    from einheri.storage.database import (
        DatabaseSchemaError,
        apply_migrations_to_path,
        schema_status,
    )

    settings = load_settings()
    try:
        apply_migrations_to_path(settings.storage.database_path)
    except DatabaseSchemaError as exc:
        data = {"error": {"code": exc.code, "message": exc.message, "details": exc.details}}
        _print_json(data)
        raise typer.Exit(1) from exc
    data = schema_status(settings.storage.database_path)
    if as_json:
        _print_json(data)
    else:
        typer.echo(f"schema_version: {data['schema_version']}")
        typer.echo(f"status: {data['status']}")


@backup_app.command("create")
def backup_create(
    destination: Annotated[Path | None, typer.Option("--destination", "-d")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Create a checksum-verified application database backup."""
    from einheri.backup import BackupError, create_backup

    settings = load_settings()
    try:
        record = create_backup(settings, destination)
    except BackupError as exc:
        _print_json({"error": {"code": exc.code, "message": exc.message}})
        raise typer.Exit(1) from exc
    data = {"path": str(record.path), "metadata": record.metadata}
    if as_json:
        _print_json(data)
    else:
        typer.echo(record.path)


@backup_app.command("list")
def backup_list(
    directory: Annotated[Path | None, typer.Option("--directory", "-d")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List valid backups in the backup directory."""
    from einheri.backup import list_backups

    records = list_backups(directory)
    data = [{"path": str(record.path), "metadata": record.metadata} for record in records]
    if as_json:
        _print_json({"backups": data})
    else:
        for record in records:
            typer.echo(f"{record.path} {record.metadata['created_at']}")


@backup_app.command("inspect")
def backup_inspect(
    backup_path: Annotated[Path, typer.Argument(help="Backup zip path.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Validate and inspect backup metadata."""
    from einheri.backup import BackupError, inspect_backup

    try:
        metadata = inspect_backup(backup_path)
    except BackupError as exc:
        _print_json({"error": {"code": exc.code, "message": exc.message}})
        raise typer.Exit(1) from exc
    if as_json:
        _print_json(metadata)
    else:
        typer.echo(f"created_at: {metadata['created_at']}")
        typer.echo(f"schema_version: {metadata['schema_version']}")
        typer.echo(f"database_sha256: {metadata['database_sha256']}")
        if "conversation_count" in metadata:
            typer.echo(
                f"conversations: {metadata['conversation_count']} "
                f"({metadata.get('conversation_message_count', 0)} messages)"
            )
            typer.echo(
                "notice: this backup contains conversation message text. "
                "Store it as private data; deleting a conversation later does not "
                "remove it from this backup."
            )
        else:
            typer.echo("conversations: not recorded (backup predates conversation history)")


@backup_app.command("restore")
def backup_restore(
    backup_path: Annotated[Path, typer.Argument(help="Backup zip path.")],
    yes: Annotated[bool, typer.Option("--yes", help="Confirm destructive restore.")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Restore application database state from a validated backup."""
    from einheri.backup import BackupError, restore_backup

    settings = load_settings()
    try:
        data = restore_backup(settings, backup_path, force=yes)
    except BackupError as exc:
        _print_json({"error": {"code": exc.code, "message": exc.message}})
        raise typer.Exit(1) from exc
    if as_json:
        _print_json(data)
    else:
        typer.echo(f"restored: {backup_path}")


@service_app.command("unit")
def service_unit(
    host: Annotated[str, typer.Option("--host")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", min=1, max=65535)] = 8090,
    executable: Annotated[
        str,
        typer.Option("--executable", help="Installed ein executable path for systemd."),
    ] = "%h/.local/bin/ein",
) -> None:
    """Print the supported systemd user unit template."""
    from einheri.systemd import render_user_unit

    typer.echo(render_user_unit(host=host, port=port, executable=executable), nl=False)


@app.command()
def capabilities(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Show authoritative live Einheri capabilities."""

    async def run() -> int:
        settings = load_settings()
        from einheri.providers.ollama import OllamaProvider

        provider = OllamaProvider(str(settings.ollama.base_url), settings.ollama.timeout_seconds)
        try:
            report = await _capability_report(settings, provider, _resolve_workspace(settings))
        finally:
            await provider.close()
        if as_json:
            _print_json(report.model_dump())
        else:
            _print_capabilities(report)
        return 0

    raise typer.Exit(asyncio.run(run()))


@inspect_app.command("workspace")
def inspect_workspace(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Inspect the resolved workspace without model inference."""
    settings = load_settings()
    data = _inspect_workspace_data(settings, _resolve_workspace(settings))
    if as_json:
        _print_json(data)
    else:
        _print_workspace_inspection(data)


@git_app.command("status")
def git_status(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Show read-only Git status for the resolved workspace."""
    settings = load_settings()
    workspace = _resolve_workspace(settings)
    if workspace is None:
        typer.echo("git status requires a registered workspace", err=True)
        raise typer.Exit(1)
    data = _git_adapter(settings, workspace).status()
    if as_json:
        _print_json(data.model_dump())
    else:
        typer.echo(f"branch: {data.branch or 'detached'}")
        typer.echo(f"head: {data.head_sha or 'unknown'}")
        if data.tracking_branch:
            typer.echo(f"tracking: {data.tracking_branch} ahead={data.ahead} behind={data.behind}")
        typer.echo(f"clean: {data.clean}")
        for label, paths in (
            ("modified", data.modified),
            ("added", data.added),
            ("deleted", data.deleted),
            ("untracked", data.untracked),
        ):
            if paths:
                typer.echo(f"{label}:")
                for path in paths[:20]:
                    typer.echo(f"  {path}")
        if data.truncated:
            typer.echo("paths: truncated")


@git_app.command("diff")
def git_diff(
    staged: Annotated[bool, typer.Option("--staged")] = False,
    path: Annotated[str | None, typer.Option("--path")] = None,
    stat_only: Annotated[bool, typer.Option("--stat")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show a bounded read-only Git diff for the resolved workspace."""
    settings = load_settings()
    workspace = _resolve_workspace(settings)
    if workspace is None:
        typer.echo("git diff requires a registered workspace", err=True)
        raise typer.Exit(1)
    try:
        data = _git_adapter(settings, workspace).diff(
            scope="staged" if staged else "working",
            path=path,
            max_chars=settings.tools.result_max_chars,
        )
    except Exception as exc:
        typer.echo(f"git diff failed: {exc}", err=True)
        raise typer.Exit(1) from exc
    if as_json:
        _print_json(data.model_dump())
    else:
        if data.stat:
            typer.echo(data.stat)
        if not stat_only and data.patch:
            typer.echo(data.patch)
        if data.truncated:
            typer.echo(
                f"diff truncated: returned={data.returned_chars} original={data.original_chars}",
                err=True,
            )


@git_app.command("log")
def git_log(
    limit: Annotated[int, typer.Option("--limit", min=1, max=50)] = 10,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show bounded read-only Git history for the resolved workspace."""
    settings = load_settings()
    workspace = _resolve_workspace(settings)
    if workspace is None:
        typer.echo("git log requires a registered workspace", err=True)
        raise typer.Exit(1)
    commits = _git_adapter(settings, workspace).log(limit=limit)
    if as_json:
        _print_json([commit.model_dump() for commit in commits])
    else:
        for commit in commits:
            typer.echo(f"{commit.short_sha}\t{commit.timestamp}\t{commit.subject}")


@app.command()
def route(
    prompt: Annotated[str, typer.Argument(help="Prompt to route without inference.")],
    task_type: Annotated[str | None, typer.Option("--task-type")] = None,
    model: Annotated[str | None, typer.Option("--model")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show deterministic model routing decision."""
    settings = load_settings()
    router = DeterministicRouter(settings)
    try:
        decision = router.route(prompt=prompt, task_type=task_type, force_model=model)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    data = {
        "selected_alias": decision.selected_alias,
        "selected_model": decision.selected_model,
        "reason": decision.reason,
        "complexity_score": decision.complexity_score,
        "forced": decision.forced,
    }
    if as_json:
        _print_json(data)
    else:
        typer.echo(f"{decision.selected_alias} -> {decision.selected_model}")
        typer.echo(f"score: {decision.complexity_score}")
        typer.echo(f"reason: {decision.reason}")


@tools_app.command("list")
def tools_list(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """List enabled host-side tools."""

    async def run() -> int:
        settings = load_settings()
        executor, provider = await _tool_executor(settings)
        try:
            specs = [spec.model_dump() for spec in executor.registry.list()]
        finally:
            await provider.close()
        if as_json:
            _print_json(specs)
        else:
            for spec in specs:
                typer.echo(
                    f"{spec['name']}\t{spec['risk']}\t"
                    f"workspace_required={spec['workspace_required']}\t"
                    f"enabled={spec['enabled']}\t"
                    f"{spec.get('origin') or spec.get('backend', 'native')}"
                )
        return 0

    raise typer.Exit(asyncio.run(run()))


@mcp_server_app.command("exports")
def mcp_server_exports(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """List Einheri native tools and inbound MCP export policy."""
    settings = load_settings()
    service, provider = _mcp_server_export_service(settings)
    try:
        states = service.list_states()
    finally:
        asyncio.run(provider.close())
    data = [
        {
            "tool": state.tool_name,
            "risk": str(state.risk),
            "backend": state.backend,
            "exported": state.exported,
            "eligible": state.eligible,
            "reason": state.reason,
        }
        for state in states
    ]
    if as_json:
        _print_json(data)
        return
    typer.echo("TOOL\tRISK\tBACKEND\tEXPORTED\tELIGIBLE")
    for item in data:
        typer.echo(
            f"{item['tool']}\t{item['risk']}\t{item['backend']}\t"
            f"{item['exported']}\t{item['eligible']}"
        )


@mcp_server_app.command("export")
def mcp_server_export(tool_name: Annotated[str, typer.Argument(help="Native tool name.")]) -> None:
    """Export one READ_ONLY native tool over Einheri's inbound MCP server."""
    settings = load_settings()
    McpServerExportError = _mcp_export_error_type()
    service, provider = _mcp_server_export_service(settings)
    try:
        state = service.export_tool(tool_name)
    except McpServerExportError as exc:
        typer.echo(f"{exc.code}: {exc.message}", err=True)
        raise typer.Exit(2) from exc
    finally:
        asyncio.run(provider.close())
    typer.echo(f"exported: {state.tool_name}")


@mcp_server_app.command("unexport")
def mcp_server_unexport(
    tool_name: Annotated[str, typer.Argument(help="Native tool name.")],
) -> None:
    """Disable inbound MCP export for one tool."""
    settings = load_settings()
    McpServerExportError = _mcp_export_error_type()
    service, provider = _mcp_server_export_service(settings)
    try:
        state = service.unexport_tool(tool_name)
    except McpServerExportError as exc:
        typer.echo(f"{exc.code}: {exc.message}", err=True)
        raise typer.Exit(2) from exc
    finally:
        asyncio.run(provider.close())
    typer.echo(f"unexported: {state.tool_name}")


@mcp_server_app.command("doctor")
def mcp_server_doctor(
    workspace: Annotated[
        str | None,
        typer.Option("--workspace", help="Registered workspace name, id, or canonical root."),
    ] = None,
    transport: Annotated[
        str,
        typer.Option("--transport", help="Transport to check: stdio or http."),
    ] = "stdio",
    host: Annotated[str, typer.Option("--host", help="HTTP bind host to validate.")] = "127.0.0.1",
    allow_remote: Annotated[
        bool,
        typer.Option("--allow-remote", help="Acknowledge non-loopback HTTP bind."),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Check inbound MCP server readiness without launching a server or model."""
    from einheri.mcp_server.authorization import McpClientAuthorizationService
    from einheri.mcp_server.server import validate_http_bind

    McpServerHttpConfigError = _mcp_http_config_error_type()
    settings = load_settings()
    checks: dict[str, object] = {}
    ok = True
    try:
        from mcp.server.mcpserver import MCPServer  # noqa: F401

        checks["sdk_available"] = True
    except Exception:
        checks["sdk_available"] = False
        ok = False
    service, provider = _mcp_server_export_service(settings)
    try:
        try:
            McpServerExportRepository(settings.storage.database_path).list()
            checks["export_table"] = True
        except Exception:
            checks["export_table"] = False
            ok = False
        try:
            resolved = (
                _workspace_repo(settings).get_workspace(workspace)
                if workspace
                else _resolve_workspace(settings)
            )
            checks["workspace"] = {
                "ok": resolved is not None,
                "name": resolved.name if resolved else None,
                "workspace_id": resolved.workspace_id if resolved else None,
            }
            if resolved is None:
                ok = False
        except KeyError:
            checks["workspace"] = {"ok": False, "error_code": "WORKSPACE_NOT_FOUND"}
            ok = False
        states = service.list_states()
        exported = [state for state in states if state.exported]
        invalid = [state for state in exported if not state.eligible]
        checks["exported_tools"] = {
            "count": len(exported),
            "invalid": [
                {
                    "tool": state.tool_name,
                    "reason": state.reason,
                }
                for state in invalid
            ],
        }
        if invalid:
            ok = False
        authz = McpClientAuthorizationService(
            McpServerPrincipalRepository(settings.storage.database_path),
            McpServerGrantRepository(settings.storage.database_path),
            McpServerExportRepository(settings.storage.database_path),
            ToolExecutionRepository(settings.storage.database_path),
            service.registry,
        )
        principal_repo = McpServerPrincipalRepository(settings.storage.database_path)
        principals = principal_repo.list()
        grant_states = []
        for principal in principals:
            for grant in authz.list_grants(principal.alias):
                grant_states.append(
                    {
                        "client": principal.alias,
                        "tool": grant.tool_name,
                        "state": grant.state,
                    }
                )
        checks["client_authorization"] = {
            "principals": len(principals),
            "grants": len(grant_states),
            "non_active": [item for item in grant_states if item["state"] != "ACTIVE"],
        }
        if transport == "http":
            auth = settings.mcp_server_auth
            jwks_endpoint = None
            if auth.jwks_url:
                parsed = urlparse(str(auth.jwks_url))
                jwks_host = parsed.hostname or ""
                port_text = f":{parsed.port}" if parsed.port else ""
                jwks_endpoint = f"{parsed.scheme}://{jwks_host}{port_text}"
            checks["http"] = {
                "stateless": True,
                "json_response": True,
                "auth_enabled": auth.enabled,
                "verifier": auth.verifier_mode,
                "resource_url": str(auth.resource_url) if auth.resource_url else None,
                "issuer_url": str(auth.issuer_url) if auth.issuer_url else None,
                "required_scopes": auth.required_scopes,
                "jwks_endpoint": jwks_endpoint,
                "jwks_algorithms": auth.jwks_algorithms if auth.verifier_mode == "jwks" else [],
                "jwks_cache_ttl_seconds": (
                    auth.jwks_cache_ttl_seconds if auth.verifier_mode == "jwks" else None
                ),
                "jwks_timeout_seconds": (
                    auth.jwks_timeout_seconds if auth.verifier_mode == "jwks" else None
                ),
                "max_request_body_bytes": auth.max_request_body_bytes,
            }
            try:
                validate_http_bind(settings, host, allow_remote=allow_remote)
                checks["http_bind"] = {"ok": True, "host": host, "allow_remote": allow_remote}
            except (McpServerHttpConfigError, ValueError) as exc:
                checks["http_bind"] = {
                    "ok": False,
                    "host": host,
                    "allow_remote": allow_remote,
                    "error_code": str(exc),
                }
                ok = False
        elif transport != "stdio":
            checks["transport"] = {"ok": False, "error_code": "UNKNOWN_TRANSPORT"}
            ok = False
    finally:
        asyncio.run(provider.close())
    data = {"ok": ok, "transport": transport, "cloud": False, "checks": checks}
    if as_json:
        _print_json(data)
    else:
        typer.echo(f"health: {'OK' if ok else 'FAIL'}")
        typer.echo(f"transport: {transport}")
        typer.echo("cloud: false")
        for name, value in checks.items():
            typer.echo(f"{name}: {value}")
    raise typer.Exit(0 if ok else 1)


@mcp_server_app.command("serve")
def mcp_server_serve(
    workspace: Annotated[
        str,
        typer.Option("--workspace", help="Registered workspace name, id, or canonical root."),
    ],
) -> None:
    """Serve exported Einheri native tools over MCP stdio."""
    from einheri.mcp_server.server import run_stdio

    settings = load_settings()
    try:
        run_stdio(settings, workspace)
    except KeyError as exc:
        typer.echo(f"WORKSPACE_NOT_FOUND: {workspace}", err=True)
        raise typer.Exit(2) from exc
    except Exception as exc:
        typer.echo(f"MCP_SERVER_FAILED: {exc}", err=True)
        raise typer.Exit(1) from exc


@mcp_server_app.command("serve-http")
def mcp_server_serve_http(
    workspace: Annotated[
        str,
        typer.Option("--workspace", help="Registered workspace name, id, or canonical root."),
    ],
    host: Annotated[str, typer.Option("--host", help="HTTP bind host.")] = "127.0.0.1",
    port: Annotated[int, typer.Option("--port", help="HTTP bind port.")] = 8765,
    allow_remote: Annotated[
        bool,
        typer.Option("--allow-remote", help="Acknowledge non-loopback HTTP bind."),
    ] = False,
) -> None:
    """Serve exported Einheri native tools over MCP Streamable HTTP."""
    from einheri.mcp_server.server import run_streamable_http

    McpServerHttpConfigError = _mcp_http_config_error_type()
    settings = load_settings()
    try:
        run_streamable_http(
            settings,
            workspace,
            host=host,
            port=port,
            allow_remote=allow_remote,
        )
    except KeyError as exc:
        typer.echo(f"WORKSPACE_NOT_FOUND: {workspace}", err=True)
        raise typer.Exit(2) from exc
    except (McpServerHttpConfigError, ValueError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(2) from exc
    except Exception as exc:
        typer.echo(f"MCP_SERVER_HTTP_FAILED: {exc}", err=True)
        raise typer.Exit(1) from exc


@mcp_server_clients_app.command("list")
def mcp_server_clients_list(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """List Einheri-local MCP principal policies."""
    settings = load_settings()
    repo = McpServerPrincipalRepository(settings.storage.database_path)
    items = [item.__dict__ for item in repo.list()]
    if as_json:
        _print_json(items)
        return
    typer.echo("ALIAS\tSTATE\tMATCH\tISSUER\tCLIENT")
    for item in items:
        state = "enabled" if item["enabled"] else "disabled"
        typer.echo(
            f"{item['alias']}\t{state}\t{item['match_mode']}\t{item['issuer']}\t{item['client_id']}"
        )


@mcp_server_clients_app.command("add")
def mcp_server_clients_add(
    alias: Annotated[str, typer.Argument(help="Einheri-local principal alias.")],
    issuer: Annotated[str, typer.Option("--issuer", help="Verified token issuer.")],
    client_id: Annotated[str, typer.Option("--client-id", help="Verified OAuth client id.")],
    subject: Annotated[
        str | None,
        typer.Option("--subject", help="Verified subject to hash for SUBJECT mode."),
    ] = None,
) -> None:
    """Add a local MCP principal policy. This is not OAuth client registration."""
    McpClientAuthorizationError = _mcp_client_authorization_error_type()
    settings = load_settings()
    service, provider = _mcp_client_authorization_service(settings)
    try:
        principal = service.create_client(
            alias=alias,
            issuer=issuer,
            client_id=client_id,
            match_mode="SUBJECT" if subject else "CLIENT",
            subject_hash=_subject_hash(subject) if subject else None,
        )
    except McpClientAuthorizationError as exc:
        typer.echo(f"{exc.code}: {exc.message}", err=True)
        raise typer.Exit(2) from exc
    finally:
        asyncio.run(provider.close())
    typer.echo(f"added: {principal.alias}")
    typer.echo(f"match: {principal.match_mode}")
    if subject:
        typer.echo("subject: stored as sha256 hash")


@mcp_server_clients_app.command("show")
def mcp_server_clients_show(
    alias: Annotated[str, typer.Argument(help="Einheri-local principal alias.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    repo = McpServerPrincipalRepository(load_settings().storage.database_path)
    item = repo.get_by_alias(alias)
    if item is None:
        typer.echo("MCP_CLIENT_NOT_FOUND", err=True)
        raise typer.Exit(2)
    data = item.__dict__
    if as_json:
        _print_json(data)
        return
    state = "enabled" if item.enabled else "disabled"
    typer.echo(f"alias: {item.alias}")
    typer.echo(f"state: {state}")
    typer.echo(f"match: {item.match_mode}")
    typer.echo(f"issuer: {item.issuer}")
    typer.echo(f"client_id: {item.client_id}")
    if item.subject_hash:
        typer.echo(f"subject_hash: {item.subject_hash}")


@mcp_server_clients_app.command("enable")
def mcp_server_clients_enable(alias: Annotated[str, typer.Argument(help="Client alias.")]) -> None:
    repo = McpServerPrincipalRepository(load_settings().storage.database_path)
    try:
        item = repo.set_enabled(alias, True)
    except KeyError as exc:
        typer.echo("MCP_CLIENT_NOT_FOUND", err=True)
        raise typer.Exit(2) from exc
    typer.echo(f"enabled: {item.alias}")


@mcp_server_clients_app.command("disable")
def mcp_server_clients_disable(alias: Annotated[str, typer.Argument(help="Client alias.")]) -> None:
    repo = McpServerPrincipalRepository(load_settings().storage.database_path)
    try:
        item = repo.set_enabled(alias, False)
    except KeyError as exc:
        typer.echo("MCP_CLIENT_NOT_FOUND", err=True)
        raise typer.Exit(2) from exc
    typer.echo(f"disabled: {item.alias}")


@mcp_server_clients_app.command("remove")
def mcp_server_clients_remove(alias: Annotated[str, typer.Argument(help="Client alias.")]) -> None:
    McpServerPrincipalRepository(load_settings().storage.database_path).delete(alias)
    typer.echo(f"removed local Einheri MCP policy for: {alias}")
    typer.echo("OAuth tokens, authorization-server clients, and audit history were not modified.")


@mcp_server_clients_app.command("effective")
def mcp_server_clients_effective(
    alias: Annotated[str, typer.Argument(help="Client alias.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    settings = load_settings()
    McpClientAuthorizationError = _mcp_client_authorization_error_type()
    service, provider = _mcp_client_authorization_service(settings)
    try:
        grants = [grant for grant in service.list_grants(alias) if grant.state == "ACTIVE"]
    except McpClientAuthorizationError as exc:
        typer.echo(f"{exc.code}: {exc.message}", err=True)
        raise typer.Exit(2) from exc
    finally:
        asyncio.run(provider.close())
    data = [{"tool": grant.tool_name, "state": grant.state} for grant in grants]
    if as_json:
        _print_json(data)
        return
    for item in data:
        typer.echo(f"{item['tool']}\t{item['state']}")


@mcp_server_grants_app.command("list")
def mcp_server_grants_list(
    alias: Annotated[str, typer.Argument(help="Client alias.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    settings = load_settings()
    McpClientAuthorizationError = _mcp_client_authorization_error_type()
    service, provider = _mcp_client_authorization_service(settings)
    try:
        grants = service.list_grants(alias)
    except McpClientAuthorizationError as exc:
        typer.echo(f"{exc.code}: {exc.message}", err=True)
        raise typer.Exit(2) from exc
    finally:
        asyncio.run(provider.close())
    data = [
        {
            "tool": grant.tool_name,
            "state": grant.state,
            "schema": grant.schema_hash,
            "approved_schema_hash": grant.grant.approved_schema_hash if grant.grant else None,
        }
        for grant in grants
    ]
    if as_json:
        _print_json(data)
        return
    typer.echo("TOOL\tSTATE\tSCHEMA")
    for item in data:
        typer.echo(f"{item['tool']}\t{item['state']}\t{item['schema'] or '-'}")


@mcp_server_grants_app.command("grant")
def mcp_server_grants_grant(
    alias: Annotated[str, typer.Argument(help="Client alias.")],
    tool_name: Annotated[str, typer.Argument(help="Globally exported tool name.")],
) -> None:
    settings = load_settings()
    McpClientAuthorizationError = _mcp_client_authorization_error_type()
    service, provider = _mcp_client_authorization_service(settings)
    try:
        grant = service.grant_tool(alias, tool_name)
    except McpClientAuthorizationError as exc:
        typer.echo(f"{exc.code}: {exc.message}", err=True)
        raise typer.Exit(2) from exc
    finally:
        asyncio.run(provider.close())
    typer.echo(f"granted: {alias} -> {tool_name}")
    typer.echo(f"schema: {grant.schema_hash}")


@mcp_server_grants_app.command("revoke")
def mcp_server_grants_revoke(
    alias: Annotated[str, typer.Argument(help="Client alias.")],
    tool_name: Annotated[str, typer.Argument(help="Tool name.")],
) -> None:
    settings = load_settings()
    McpClientAuthorizationError = _mcp_client_authorization_error_type()
    service, provider = _mcp_client_authorization_service(settings)
    try:
        grant = service.revoke_tool(alias, tool_name)
    except (McpClientAuthorizationError, KeyError) as exc:
        code = exc.code if isinstance(exc, McpClientAuthorizationError) else "MCP_GRANT_NOT_FOUND"
        typer.echo(code, err=True)
        raise typer.Exit(2) from exc
    finally:
        asyncio.run(provider.close())
    typer.echo(f"revoked: {alias} -> {tool_name}")
    typer.echo(f"state: {grant.state}")


def _subject_hash(subject: str) -> str:
    return hashlib.sha256(subject.encode("utf-8")).hexdigest()


@mcp_app.command("list")
def mcp_list(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """List configured local stdio MCP servers."""
    service = _mcp_config_service()
    data = {"config_source": service.config_source, "servers": service.list_servers()}
    if as_json:
        _print_json(data)
        return
    typer.echo(f"config_source: {data['config_source']}")
    for item in data["servers"]:
        state = "enabled" if item["enabled"] else "disabled"
        discovered = item["discovered_tools"]
        tools = (
            f"{item['allowed_tools']}/{discovered}"
            if discovered is not None
            else str(item["allowed_tools"])
        )
        typer.echo(f"{item['name']}\t{state}\ttools={tools}\tsource={item['config_source']}")


@mcp_app.command("add")
def mcp_add(
    name: Annotated[str, typer.Argument(help="MCP server name.")],
    command: Annotated[str, typer.Option("--command", help="Executable path or name.")],
    args: Annotated[list[str] | None, typer.Option("--arg", help="Argument argv entry.")] = None,
    cwd: Annotated[str | None, typer.Option("--cwd", help="Server working directory.")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Add a disabled persistent local stdio MCP server."""
    McpConfigurationError = _mcp_configuration_error_type()
    service = _mcp_config_service()
    try:
        server = service.add_server(name, command, args or [], cwd)
    except McpConfigurationError as exc:
        raise typer.Exit(_mcp_error(exc)) from exc
    if as_json:
        _print_json({"server": server, "state": "disabled", "config_source": service.config_source})
        return
    typer.echo(f"Added MCP server '{server['name']}'")
    typer.echo("state: disabled")
    typer.echo(f"command: {server['command']}")
    typer.echo("Next:")
    typer.echo(f"  ein mcp refresh {server['name']}")


@mcp_app.command("remove")
def mcp_remove(
    name: Annotated[str, typer.Argument(help="MCP server name.")],
    yes: Annotated[bool, typer.Option("--yes", help="Do not prompt.")] = False,
) -> None:
    """Remove Einheri MCP configuration only."""
    if not yes and not typer.confirm(
        "Remove Einheri MCP configuration only? Server files/executables are not deleted."
    ):
        raise typer.Exit(1)
    service = _mcp_config_service()
    McpConfigurationError = _mcp_configuration_error_type()
    try:
        service.remove_server(name)
    except McpConfigurationError as exc:
        raise typer.Exit(_mcp_error(exc)) from exc
    typer.echo(f"Removed MCP server '{name}' configuration only.")


@mcp_app.command("enable")
def mcp_enable(name: Annotated[str, typer.Argument(help="MCP server name.")]) -> None:
    """Enable a configured MCP server without launching it."""
    service = _mcp_config_service()
    McpConfigurationError = _mcp_configuration_error_type()
    try:
        service.set_enabled(name, True)
    except McpConfigurationError as exc:
        raise typer.Exit(_mcp_error(exc)) from exc
    typer.echo(f"Enabled MCP server '{name}'")


@mcp_app.command("disable")
def mcp_disable(name: Annotated[str, typer.Argument(help="MCP server name.")]) -> None:
    """Disable a configured MCP server while retaining policies and discovery."""
    service = _mcp_config_service()
    McpConfigurationError = _mcp_configuration_error_type()
    try:
        service.set_enabled(name, False)
    except McpConfigurationError as exc:
        raise typer.Exit(_mcp_error(exc)) from exc
    typer.echo(f"Disabled MCP server '{name}'")


@mcp_app.command("inspect")
def mcp_inspect(
    server_name: Annotated[str, typer.Argument(help="Configured MCP server name.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Inspect configured MCP server policy without exposing secrets."""
    service = _mcp_config_service()
    McpConfigurationError = _mcp_configuration_error_type()
    try:
        data = service.inspect_server(server_name)
    except McpConfigurationError as exc:
        raise typer.Exit(_mcp_error(exc)) from exc
    if as_json:
        _print_json(data)
        return
    typer.echo(f"server: {data['name']}")
    typer.echo(f"server id: {data['server_id'] or 'ephemeral'}")
    typer.echo(f"transport: {data['transport']}")
    typer.echo(f"enabled: {data['enabled']}")
    typer.echo(f"command: {data['command']}")
    typer.echo(f"args count: {data['args_count']}")
    typer.echo(f"cwd: {data['cwd'] or 'default'}")
    typer.echo(
        f"timeouts: startup={data['startup_timeout_seconds']} call={data['call_timeout_seconds']}"
    )
    typer.echo(f"env refs: {len(data['env_refs'])}")
    typer.echo(f"allowed tools: {data['allowed_tools']}")
    typer.echo(f"discovered tools: {data['discovered_tools']}")
    typer.echo(f"last refresh: {data['last_refresh'] or 'never'}")
    typer.echo("Trust boundary: Einheri controls MCP tool calls, not the server process sandbox.")


@mcp_app.command("refresh")
def mcp_refresh(
    server_name: Annotated[str, typer.Argument(help="Configured MCP server name.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Launch a configured local server and persist bounded tool discovery."""

    async def run() -> int:
        service = _mcp_config_service()
        McpConfigurationError = _mcp_configuration_error_type()
        try:
            states = await service.refresh(server_name)
        except McpConfigurationError as exc:
            return _mcp_error(exc)
        except Exception as exc:
            typer.echo(f"MCP_REFRESH_FAILED: {exc}", err=True)
            return 1
        if as_json:
            _print_json({"server": server_name, "tools": states})
        else:
            typer.echo(f"server: {server_name}")
            typer.echo(f"discovered: {len([state for state in states if state['last_seen_at']])}")
            for state in states:
                typer.echo(f"{state['remote_name']}\t{state['state']}")
        return 0

    raise typer.Exit(asyncio.run(run()))


@mcp_app.command("tools")
def mcp_tools(
    server_name: Annotated[str, typer.Argument(help="Configured MCP server name.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show latest MCP tool discovery and trust state without executing tools."""

    async def run() -> int:
        from einheri.mcp_gateway.client import LocalStdioMcpClient

        McpConfigurationError = _mcp_configuration_error_type()
        settings = load_settings()
        service = _mcp_config_service(settings)
        if service.override_active:
            server = _mcp_server(settings, server_name)
            client = LocalStdioMcpClient(
                server,
                max_schema_chars=settings.mcp.max_schema_chars,
                max_description_chars=settings.mcp.max_description_chars,
                stderr_max_chars=settings.mcp.stderr_max_chars,
            )
            descriptors = await client.discover(settings.mcp.max_tools_per_server)
            data = [descriptor.model_dump() for descriptor in descriptors]
        else:
            try:
                data = service.tool_states(server_name)
            except McpConfigurationError as exc:
                return _mcp_error(exc)
        if as_json:
            _print_json(data)
        else:
            for item in data:
                status = item.get("state") or (
                    "IMPORTED" if item["enabled"] else item["blocked_reason"]
                )
                typer.echo(
                    f"{item['remote_name']}\t{item['einheri_name']}\t"
                    f"{item.get('risk') or '-'}\t{status}\t{item['description'][:80]}"
                )
        return 0

    raise typer.Exit(asyncio.run(run()))


@mcp_app.command("allow-tool")
def mcp_allow_tool(
    server_name: Annotated[str, typer.Argument(help="Configured MCP server name.")],
    remote_name: Annotated[str, typer.Argument(help="Remote MCP tool name.")],
    risk: Annotated[
        str,
        typer.Option("--risk", help="Einheri risk classification."),
    ] = "READ_ONLY",
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Allow one discovered MCP tool and pin its current schema hash."""
    service = _mcp_config_service()
    McpConfigurationError = _mcp_configuration_error_type()
    try:
        state = service.allow_tool(server_name, remote_name, risk)
    except McpConfigurationError as exc:
        raise typer.Exit(_mcp_error(exc)) from exc
    if as_json:
        _print_json(state)
        return
    typer.echo("Allowed:")
    typer.echo(f"  {state['einheri_name']}")
    typer.echo("risk:")
    typer.echo(f"  {state['risk']}")
    typer.echo("schema:")
    typer.echo(f"  pinned {state['approved_schema_hash']}")


@mcp_app.command("deny-tool")
def mcp_deny_tool(
    server_name: Annotated[str, typer.Argument(help="Configured MCP server name.")],
    remote_name: Annotated[str, typer.Argument(help="Remote MCP tool name.")],
) -> None:
    """Deny one MCP tool while retaining discovery metadata."""
    service = _mcp_config_service()
    McpConfigurationError = _mcp_configuration_error_type()
    try:
        service.deny_tool(server_name, remote_name)
    except McpConfigurationError as exc:
        raise typer.Exit(_mcp_error(exc)) from exc
    typer.echo(f"Denied MCP tool '{remote_name}' on '{server_name}'")


@mcp_app.command("doctor")
def mcp_doctor(
    server_name: Annotated[str, typer.Argument(help="Configured MCP server name.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Check local stdio MCP configuration and discovery without calling tools."""

    async def run() -> int:
        from einheri.mcp_gateway.client import LocalStdioMcpClient

        McpConfigurationError = _mcp_configuration_error_type()
        settings = load_settings()
        service = _mcp_config_service(settings)
        try:
            server = service.runtime_server(server_name, require_enabled=False)
            env_refs = [] if service.override_active else service.env_refs(server_name)
        except McpConfigurationError as exc:
            if as_json:
                _print_json(
                    {"server": server_name, "health": {"ok": False, "error_code": exc.code}}
                )
            else:
                typer.echo(f"server: {server_name}")
                typer.echo("health: FAIL")
                typer.echo(f"error: {exc.code}", err=True)
            return 1
        client = LocalStdioMcpClient(
            server,
            max_schema_chars=settings.mcp.max_schema_chars,
            max_description_chars=settings.mcp.max_description_chars,
            stderr_max_chars=settings.mcp.stderr_max_chars,
        )
        health = await client.health()
        missing_env = [ref["host_source_name"] for ref in env_refs if not ref["host_set"]]
        if missing_env:
            health = {
                "ok": False,
                "error_code": "MCP_ENV_REFERENCE_MISSING",
                "missing": missing_env,
            }
        data = {
            "server": server.name,
            "enabled": server.enabled,
            "config_source": service.config_source,
            "health": health,
        }
        if as_json:
            _print_json(data)
        else:
            typer.echo(f"server: {server.name}")
            typer.echo(f"health: {'PASS' if health['ok'] else 'FAIL'}")
            if not health["ok"]:
                typer.echo(f"error: {health.get('error_code')}", err=True)
        return 0 if health["ok"] else 1

    raise typer.Exit(asyncio.run(run()))


@mcp_env_ref_app.command("set")
def mcp_env_ref_set(
    server_name: Annotated[str, typer.Argument(help="Configured MCP server name.")],
    child_name: Annotated[str, typer.Argument(help="Child process env var name.")],
    host_source_name: Annotated[
        str,
        typer.Argument(help="Host env var name to resolve at launch."),
    ],
) -> None:
    """Persist an MCP env reference by variable name only."""
    service = _mcp_config_service()
    McpConfigurationError = _mcp_configuration_error_type()
    try:
        service.set_env_ref(server_name, child_name, host_source_name)
    except McpConfigurationError as exc:
        raise typer.Exit(_mcp_error(exc)) from exc
    state = "set" if os.environ.get(host_source_name) is not None else "missing"
    typer.echo(f"{child_name} <- {host_source_name} ({state})")


@mcp_env_ref_app.command("list")
def mcp_env_ref_list(
    server_name: Annotated[str, typer.Argument(help="Configured MCP server name.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List MCP env references without printing secret values."""
    service = _mcp_config_service()
    McpConfigurationError = _mcp_configuration_error_type()
    try:
        refs = service.env_refs(server_name)
    except McpConfigurationError as exc:
        raise typer.Exit(_mcp_error(exc)) from exc
    if as_json:
        _print_json(refs)
        return
    for ref in refs:
        state = "set" if ref["host_set"] else "missing"
        typer.echo(f"{ref['child_name']} <- {ref['host_source_name']} ({state})")


@mcp_env_ref_app.command("remove")
def mcp_env_ref_remove(
    server_name: Annotated[str, typer.Argument(help="Configured MCP server name.")],
    child_name: Annotated[str, typer.Argument(help="Child process env var name.")],
) -> None:
    """Remove an MCP env reference."""
    service = _mcp_config_service()
    McpConfigurationError = _mcp_configuration_error_type()
    try:
        service.remove_env_ref(server_name, child_name)
    except McpConfigurationError as exc:
        raise typer.Exit(_mcp_error(exc)) from exc
    typer.echo(f"Removed env reference {child_name} from {server_name}")


@tools_app.command("run")
def tools_run(
    name: Annotated[str, typer.Argument(help="Tool name.")],
    args_json: Annotated[str, typer.Argument(help="JSON object arguments.")] = "{}",
    allow_mutations: Annotated[
        bool,
        typer.Option(
            "--allow-mutations",
            help="Permit mutating tools to reach the approval gate.",
        ),
    ] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Run a tool through the same policy/executor used by chat."""

    async def run() -> int:
        settings = load_settings()
        executor, provider = await _tool_executor(settings)
        workspace = _resolve_workspace(settings)
        try:
            raw_args = json.loads(args_json)
            if not isinstance(raw_args, dict):
                typer.echo("tool arguments must be a JSON object", err=True)
                return 2
            result = await executor.execute(
                ToolInvocation(tool_call_id="cli-tool-run", name=name, arguments=raw_args),
                ToolExecutionContext(
                    request_id="cli-tool-run",
                    tool_call_id="cli-tool-run",
                    workspace=workspace,
                    workspace_root=Path(workspace.canonical_root) if workspace else None,
                    sensitivity="private",
                    execution_mode="local_only",
                    caller_cwd=_invocation_cwd(),
                    allow_mutations=allow_mutations,
                ),
                tools_enabled=settings.tools.enabled,
                allow_mutations=allow_mutations,
                approval_handler=_cli_approval_prompt if allow_mutations else None,
            )
        except json.JSONDecodeError:
            typer.echo("tool arguments must be valid JSON", err=True)
            return 2
        finally:
            await provider.close()
        if as_json:
            _print_json(result.model_dump())
        else:
            typer.echo(f"tool: {result.tool_name}")
            typer.echo(f"status: {result.status.value}")
            if result.error_code:
                typer.echo(f"error: {result.error_code}")
            elif name == "workspace.info":
                workspace_data = result.content.get("workspace", {})
                typer.echo(f"workspace: {workspace_data.get('name')}")
                typer.echo(f"root: {workspace_data.get('canonical_root')}")
            elif name == "workspace.files":
                for entry in result.content.get("entries", []):
                    typer.echo(f"{entry['type']}\t{entry['path']}")
            elif name == "knowledge.search":
                for item in result.content.get("results", []):
                    line = item["display_name"]
                    if item.get("start_line"):
                        line += f":{item['start_line']}"
                    typer.echo(line)
            elif name == "system.capabilities":
                for item in result.content.get("capabilities", []):
                    typer.echo(f"{item['name']}\t{item['state']}")
            elif name == "workspace.read":
                typer.echo(f"path: {result.content.get('path')}")
                typer.echo(result.content.get("content", ""))
            elif name == "git.status":
                typer.echo(f"branch: {result.content.get('branch') or 'detached'}")
                typer.echo(f"clean: {result.content.get('clean')}")
            elif name == "git.diff":
                typer.echo(result.content.get("stat", ""))
                if result.content.get("patch"):
                    typer.echo(result.content["patch"])
            elif name == "git.log":
                for commit in result.content.get("commits", []):
                    typer.echo(f"{commit['short_sha']}\t{commit['subject']}")
            elif name == "workspace.patch":
                if result.approval_id:
                    typer.echo(f"approval: {result.approval_id}")
                if result.content.get("path"):
                    typer.echo(f"path: {result.content['path']}")
                if result.content.get("before_sha256"):
                    typer.echo(f"before: {result.content['before_sha256']}")
                    typer.echo(f"after: {result.content.get('after_sha256')}")
        return 0 if result.error_code is None else 1

    raise typer.Exit(asyncio.run(run()))


@approvals_app.command("list")
def approvals_list(
    limit: Annotated[int, typer.Option("--limit", min=1, max=100)] = 20,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List recent mutation approval metadata."""
    settings = load_settings()
    records = [
        _approval_record_public(record)
        for record in ToolApprovalRepository(settings.storage.database_path).recent(limit)
    ]
    if as_json:
        _print_json(records)
        return
    for record in records:
        typer.echo(
            f"{record['created_at']}\t{record['state']}\t{record['tool_name']}\t"
            f"{record.get('path', '-')}\t{record['approval_id']}"
        )


@approvals_app.command("show")
def approvals_show(
    approval_id: Annotated[str, typer.Argument(help="Approval id.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show metadata for one mutation approval."""
    settings = load_settings()
    record = ToolApprovalRepository(settings.storage.database_path).get(approval_id)
    if record is None:
        typer.echo("approval not found", err=True)
        raise typer.Exit(1)
    data = _approval_record_public(record)
    if as_json:
        _print_json(data)
        return
    for key, value in data.items():
        typer.echo(f"{key}: {value}")


@approvals_app.command("deny")
def approvals_deny(approval_id: Annotated[str, typer.Argument(help="Approval id.")]) -> None:
    """Mark a pending approval denied without applying it."""
    settings = load_settings()
    repo = ToolApprovalRepository(settings.storage.database_path)
    record = repo.get(approval_id)
    if record is None:
        typer.echo("approval not found", err=True)
        raise typer.Exit(1)
    if record["state"] != "PENDING":
        typer.echo(f"approval is {record['state']}; only PENDING approvals can be denied", err=True)
        raise typer.Exit(1)
    repo.set_state(approval_id, "DENIED", field="decided_at")
    typer.echo(f"approval denied: {approval_id}")


@app.command()
def ask(
    prompt: Annotated[str, typer.Argument(help="Prompt to send through Einheri.")],
    task_type: Annotated[str | None, typer.Option("--task-type")] = None,
    model: Annotated[str | None, typer.Option("--model")] = None,
    mode: Annotated[str, typer.Option("--mode")] = "local_only",
    allow_cloud: Annotated[bool, typer.Option("--allow-cloud")] = False,
    allow_knowledge_cloud: Annotated[bool, typer.Option("--allow-knowledge-cloud")] = False,
    knowledge: Annotated[list[str] | None, typer.Option("--knowledge")] = None,
    no_knowledge: Annotated[bool, typer.Option("--no-knowledge")] = False,
    knowledge_mode: Annotated[str, typer.Option("--knowledge-mode")] = "hybrid",
    knowledge_top_k: Annotated[int | None, typer.Option("--knowledge-top-k")] = None,
    knowledge_context_chars: Annotated[
        int | None,
        typer.Option("--knowledge-context-chars", min=500, max=64000),
    ] = None,
    knowledge_max_chunks_per_source: Annotated[
        int | None,
        typer.Option("--knowledge-max-chunks-per-source", min=1, max=50),
    ] = None,
    sensitivity: Annotated[str, typer.Option("--sensitivity")] = "private",
    fallback_to_local: Annotated[bool, typer.Option("--fallback-to-local")] = False,
    tools: Annotated[bool, typer.Option("--tools")] = False,
    allow_mutations: Annotated[
        bool,
        typer.Option(
            "--allow-mutations",
            help="Expose mutating tools; every mutation still requires approval.",
        ),
    ] = False,
    temperature: Annotated[float, typer.Option("--temperature")] = 0.2,
    max_tokens: Annotated[int | None, typer.Option("--max-tokens")] = None,
    output_profile: Annotated[
        str,
        typer.Option("--output-profile", help="Response profile: concise, standard, or detailed."),
    ] = "standard",
    no_stream: Annotated[bool, typer.Option("--no-stream")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Run a local AI request."""

    async def run() -> int:
        settings = load_settings()
        provider = None
        knowledge_request = None
        effective_tools = tools
        try:
            if no_knowledge and knowledge:
                typer.echo("--no-knowledge cannot be combined with --knowledge", err=True)
                return 2
            if output_profile not in {"concise", "standard", "detailed"}:
                typer.echo("--output-profile must be concise, standard, or detailed", err=True)
                return 2
            workspace = None if knowledge else _resolve_workspace(settings)
            selected_knowledge = knowledge
            if workspace is not None and not no_knowledge:
                selected_knowledge = [workspace.collection_id]
                freshness_service, freshness_provider = _new_knowledge_service(settings)
                try:
                    freshness = freshness_service.freshness(
                        workspace.collection_id,
                        workspace.canonical_root,
                    )
                finally:
                    await freshness_provider.close()
                if freshness["state"] in {"STALE", "ERROR"}:
                    _print_json(
                        {
                            "error": {
                                "code": "KNOWLEDGE_STALE",
                                "message": (
                                    "Workspace knowledge is not fresh. "
                                    "Run `ein knowledge refresh "
                                    f"{workspace.collection_id} {workspace.canonical_root}` "
                                    "or `ein index` before grounded ask."
                                ),
                                "request_id": "cli",
                                "details": {
                                    "workspace_id": workspace.workspace_id,
                                    "collection_id": workspace.collection_id,
                                    "freshness": freshness,
                                },
                            }
                        }
                    )
                    return 1
            knowledge_request = (
                KnowledgeRequest(
                    collections=selected_knowledge,
                    mode=knowledge_mode,
                    top_k=knowledge_top_k or INTERACTIVE_GROUNDED_TOP_K,
                    context_max_chars=(
                        knowledge_context_chars or INTERACTIVE_GROUNDED_CONTEXT_CHARS
                    ),
                    max_chunks_per_source=(
                        knowledge_max_chunks_per_source
                        or INTERACTIVE_GROUNDED_MAX_CHUNKS_PER_SOURCE
                    ),
                )
                if selected_knowledge and not no_knowledge
                else None
            )
            effective_max_tokens = (
                max_tokens
                if max_tokens is not None
                else (
                    160
                    if output_profile == "concise"
                    else 768
                    if output_profile == "detailed"
                    else (
                        INTERACTIVE_GROUNDED_MAX_TOKENS
                        if knowledge_request and mode in {"local_only", "local_first"}
                        else PLAIN_LOCAL_MAX_TOKENS
                    )
                )
            )
            metadata = {
                "client_surface": "cli_interactive",
                "output_profile": output_profile,
            }
            if workspace is not None:
                metadata.update(
                    {
                        "workspace_id": workspace.workspace_id,
                        "caller_cwd": _invocation_cwd().as_posix(),
                    }
                )
            try:
                service, provider = await _service(
                    settings,
                    include_knowledge=knowledge_request is not None,
                    include_tools=effective_tools,
                )
            except TypeError as exc:
                if "include_knowledge" not in str(exc):
                    raise
                service, provider = await _service(settings)
            chat_request = ChatRequest(
                messages=[ChatMessage(role="user", content=prompt)],
                task_type=task_type,
                force_model=model,
                execution_mode=mode,
                allow_cloud=allow_cloud,
                allow_knowledge_cloud=allow_knowledge_cloud,
                sensitivity=sensitivity,
                fallback_to_local=fallback_to_local,
                temperature=temperature,
                max_tokens=effective_max_tokens,
                metadata=metadata,
                knowledge=knowledge_request,
                tools_enabled=effective_tools,
                allow_mutations=allow_mutations,
            )
            response = None
            if not as_json and not no_stream and hasattr(service, "chat_stream"):
                async for event in service.chat_stream(chat_request, request_id="cli"):
                    name = event.get("event")
                    if name == "response.started":
                        typer.echo(
                            f"provider: ollama alias: {event.get('model_alias')}",
                            err=True,
                        )
                    elif name == "knowledge.status":
                        info = event.get("knowledge")
                        if isinstance(info, dict):
                            typer.echo(
                                "knowledge: "
                                f"{info.get('evidence_selected', 0)}/"
                                f"{info.get('evidence_available', 0)} evidence, "
                                f"{info.get('context_chars', 0)} chars",
                                err=True,
                            )
                    elif name == "tool.completed":
                        tool = event.get("tool")
                        if isinstance(tool, dict):
                            typer.echo(
                                f"tool: {tool.get('tool_name')} status: {tool.get('status')}",
                                err=True,
                            )
                    elif name == "response.delta":
                        typer.echo(event.get("delta") or "", nl=False)
                    elif name == "response.completed":
                        raw = event.get("response")
                        if isinstance(raw, dict):
                            response = ChatResponse.model_validate(raw)
                typer.echo("")
                return 0
            response = await service.chat(chat_request, request_id="cli")
        except OrchestrationError as exc:
            if not as_json and exc.code == "INFERENCE_TIMEOUT":
                _print_inference_timeout_guidance(
                    exc,
                    grounded=knowledge_request is not None,
                    tools_enabled=effective_tools,
                )
            _print_json(
                {
                    "error": {
                        "code": exc.code,
                        "message": exc.message,
                        "request_id": "cli",
                        "details": exc.details,
                    }
                }
            )
            return 1
        finally:
            if provider is not None:
                await provider.close()
        if as_json:
            _print_json(response.model_dump())
        else:
            should_hint_init = (
                response.knowledge.used is False
                and not knowledge
                and not no_knowledge
                and _resolve_workspace(load_settings()) is None
            )
            if should_hint_init:
                typer.echo(
                    "Project knowledge is not initialized for this directory. "
                    "Run `ein init` to enable it.",
                    err=True,
                )
            typer.echo(f"provider: {response.provider} alias: {response.model_alias}", err=True)
            if response.knowledge.used:
                typer.echo(
                    "knowledge: "
                    f"{response.knowledge.evidence_selected}/"
                    f"{response.knowledge.evidence_available} evidence, "
                    f"{response.knowledge.context_chars} chars",
                    err=True,
                )
            for call in response.tools.calls:
                typer.echo(f"tool: {call.tool_name} status: {call.status}", err=True)
            if response.cloud.used:
                cost = response.cloud.actual_cost_usd
                charged = response.cloud.charged_cost_usd
                if cost is not None:
                    typer.echo(f"cloud cost: ${cost:.6f}", err=True)
                elif charged is not None:
                    typer.echo(f"cloud charged reservation: ${charged:.6f}", err=True)
            typer.echo(response.content)
        return 0

    raise typer.Exit(asyncio.run(run()))


@app.command()
def benchmark(
    prompt: Annotated[str, typer.Argument(help="Prompt to benchmark without printing content.")],
    model: Annotated[str | None, typer.Option("--model")] = None,
    knowledge: Annotated[list[str] | None, typer.Option("--knowledge")] = None,
    no_knowledge: Annotated[bool, typer.Option("--no-knowledge")] = False,
    knowledge_mode: Annotated[str, typer.Option("--knowledge-mode")] = "hybrid",
    knowledge_top_k: Annotated[int | None, typer.Option("--knowledge-top-k")] = None,
    knowledge_context_chars: Annotated[
        int | None,
        typer.Option("--knowledge-context-chars", min=500, max=64000),
    ] = None,
    knowledge_max_chunks_per_source: Annotated[
        int | None,
        typer.Option("--knowledge-max-chunks-per-source", min=1, max=50),
    ] = None,
    max_tokens: Annotated[int, typer.Option("--max-tokens")] = 256,
    turns: Annotated[
        int,
        typer.Option(
            "--turns",
            min=1,
            max=20,
            help="Run a conversation of this many turns (in memory, nothing is stored).",
        ),
    ] = 1,
) -> None:
    """Benchmark a local request and print metadata only."""

    async def run() -> int:
        settings = load_settings()
        service, provider = await _service(settings)
        started = time.perf_counter()
        try:
            if no_knowledge and knowledge:
                typer.echo("--no-knowledge cannot be combined with --knowledge", err=True)
                return 2
            workspace = None if knowledge or no_knowledge else _resolve_workspace(settings)
            selected_knowledge = knowledge
            if workspace is not None:
                selected_knowledge = [workspace.collection_id]
            knowledge_request = (
                KnowledgeRequest(
                    collections=selected_knowledge,
                    mode=knowledge_mode,
                    top_k=knowledge_top_k,
                    context_max_chars=knowledge_context_chars,
                    max_chunks_per_source=knowledge_max_chunks_per_source,
                )
                if selected_knowledge and not no_knowledge
                else None
            )
            if turns > 1:
                data = await _benchmark_conversation(
                    settings,
                    service,
                    prompt,
                    turns=turns,
                    model=model,
                    max_tokens=max_tokens,
                    knowledge_request=knowledge_request,
                )
                data["total_wall_ms"] = int((time.perf_counter() - started) * 1000)
                _print_json(data)
                return 0 if data["success"] else 1
            response = await service.chat(
                ChatRequest(
                    messages=[ChatMessage(role="user", content=prompt)],
                    force_model=model,
                    execution_mode="local_only",
                    allow_cloud=False,
                    allow_knowledge_cloud=False,
                    max_tokens=max_tokens,
                    knowledge=knowledge_request,
                    metadata={"benchmark": True},
                ),
                request_id="cli-benchmark",
            )
            data = _response_metrics(response)
            data["total_wall_ms"] = int((time.perf_counter() - started) * 1000)
            _print_json(data)
            return 0
        except OrchestrationError as exc:
            _print_json(
                {
                    "success": False,
                    "error": {
                        "code": exc.code,
                        "message": exc.message,
                        "details": exc.details,
                    },
                    "total_wall_ms": int((time.perf_counter() - started) * 1000),
                }
            )
            return 1
        finally:
            await provider.close()

    raise typer.Exit(asyncio.run(run()))


@perf_app.command("status")
def perf_status(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Show local performance policy without running model inference."""
    settings = load_settings()
    paths = default_paths()
    data = {
        "service": "einheri",
        "paths": {
            "config_dir": paths.config_dir,
            "data_dir": paths.data_dir,
            "cache_dir": paths.cache_dir,
            "config_file": paths.config_file,
            "database_file": settings.storage.database_path,
        },
        "models": {
            "aliases": settings.local_model_aliases,
            "embedding": settings.models.embedding,
        },
        "ollama": {
            "base_url": str(settings.ollama.base_url),
            "timeout_seconds": settings.ollama.timeout_seconds,
            "keep_alive": {
                "local-fast": settings.ollama.local_fast_keep_alive,
                "local-general": settings.ollama.local_general_keep_alive,
                "embedding": settings.ollama.embedding_keep_alive,
            },
            "num_ctx": {
                "local-fast-grounded": settings.ollama.local_fast_grounded_num_ctx,
            },
            "think": {
                "default": False,
                "sent_explicitly": True,
            },
        },
        "knowledge": {
            "chat_top_k": settings.knowledge.chat_top_k,
            "chat_context_max_chars": settings.knowledge.chat_context_max_chars,
            "chat_max_chunks_per_source": settings.knowledge.chat_max_chunks_per_source,
        },
        "streaming": {
            "provider_streaming": True,
            "cli_default": True,
            "native_sse": "/v1/chat/stream",
            "openai_compatible_stream": "/v1/chat/completions stream=true",
        },
        "tools": {
            "max_calls_per_request": settings.tools.max_calls_per_request,
            "result_max_chars": settings.tools.result_max_chars,
            "timeout_seconds": settings.tools.timeout_seconds,
        },
        "operations": {
            "model_concurrency_limit": settings.operations.max_concurrent_model_requests,
            "model_backpressure_timeout_seconds": (
                settings.operations.model_backpressure_timeout_seconds
            ),
            "tool_concurrency_limit": settings.operations.max_concurrent_tool_requests,
            "mcp_concurrency_limit": settings.operations.max_concurrent_mcp_calls,
            "mcp_reuse_enabled": False,
            "model_pass_defaults": {
                "plain": 1,
                "grounded": 1,
                "tool": 2,
                "grounded_tool": 2,
                "mcp": 2,
            },
        },
        "telemetry": {
            "request_stage_timing": True,
            "ollama_native_timing": True,
            "stores_prompt_or_response": False,
        },
        "cloud": {
            "default_used": False,
            "default_attempted": False,
        },
    }
    if as_json:
        _print_json(data)
        return
    typer.echo("Performance")
    typer.echo(f"  service          {data['service']}")
    typer.echo(f"  config          {paths.config_file}")
    typer.echo(f"  database        {settings.storage.database_path}")
    typer.echo(f"  cache           {paths.cache_dir}")
    typer.echo(f"  local-fast       {data['models']['aliases']['local-fast']}")
    typer.echo(f"  local-general    {data['models']['aliases']['local-general']}")
    typer.echo(f"  embedding        {data['models']['embedding']}")
    typer.echo(f"  keep_alive fast  {settings.ollama.local_fast_keep_alive}")
    typer.echo(f"  keep_alive gen   {settings.ollama.local_general_keep_alive}")
    typer.echo(f"  keep_alive emb   {settings.ollama.embedding_keep_alive}")
    typer.echo(f"  grounded num_ctx {settings.ollama.local_fast_grounded_num_ctx}")
    typer.echo(f"  model concurrency {settings.operations.max_concurrent_model_requests}")
    typer.echo(f"  backpressure wait {settings.operations.model_backpressure_timeout_seconds}s")
    typer.echo("  think default    false explicit")
    typer.echo("  telemetry        stage timings + Ollama native timings")


@app.command()
def init(
    path: Annotated[str | None, typer.Argument(help="Workspace path.")] = None,
    name: Annotated[str | None, typer.Option("--name")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Register the current workspace and run its first local knowledge index."""

    async def run() -> int:
        settings = load_settings()
        root = _workspace_root(path)
        workspace_name = _workspace_name(root, name)
        repo = _workspace_repo(settings)
        knowledge_service, provider = _new_knowledge_service(settings)
        try:
            collection = knowledge_service.create_collection(_collection_name(workspace_name))
            workspace = repo.create_workspace(
                name=workspace_name,
                canonical_root=root,
                collection_id=collection.collection_id,
            )
        except Exception as exc:
            typer.echo(f"workspace init failed: {exc}", err=True)
            return 1
        finally:
            await provider.close()
        try:
            result, status_value = await _run_workspace_index(
                settings,
                workspace,
                show_progress=not as_json,
            )
        except KeyboardInterrupt:
            typer.echo("Workspace registered. Initial index interrupted.", err=True)
            typer.echo("Run `ein index` to continue.", err=True)
            return 130
        except OrchestrationError as exc:
            _print_json(
                {"error": {"code": exc.code, "message": exc.message, "details": exc.details}}
            )
            return 1
        data = {
            "workspace": repo.status(workspace.workspace_id)["workspace"],
            "index": result,
            "status": status_value,
        }
        if as_json:
            _print_json(data)
        else:
            typer.echo(f"workspace: {workspace.name}")
            typer.echo(f"root: {workspace.canonical_root}")
            typer.echo(
                f"indexed={result['documents_indexed']} unchanged={result['files_unchanged']} "
                f"chunks={result['chunks_created']} embedding_batches={result['embedding_batches']}"
            )
        return 0

    raise typer.Exit(asyncio.run(run()))


@app.command()
def index(
    workspace_name: Annotated[str | None, typer.Option("--workspace")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Reindex the current registered workspace."""

    async def run() -> int:
        settings = load_settings()
        repo = _workspace_repo(settings)
        try:
            workspace = (
                repo.get_workspace(workspace_name)
                if workspace_name
                else _resolve_workspace(settings)
            )
        except KeyError:
            typer.echo("workspace not found", err=True)
            return 1
        if workspace is None:
            typer.echo("No workspace is initialized for this directory.", err=True)
            typer.echo("Run `ein init` to enable project knowledge.", err=True)
            return 1
        try:
            result, status_value = await _run_workspace_index(
                settings,
                workspace,
                show_progress=not as_json,
            )
        except KeyboardInterrupt:
            typer.echo("Index interrupted. Run `ein index` to continue.", err=True)
            return 130
        except OrchestrationError as exc:
            _print_json(
                {"error": {"code": exc.code, "message": exc.message, "details": exc.details}}
            )
            return 1
        if as_json:
            _print_json({"workspace": workspace.__dict__, "index": result, "status": status_value})
        else:
            typer.echo(
                f"indexed={result['documents_indexed']} unchanged={result['files_unchanged']} "
                f"deleted={result['documents_deleted']} chunks={result['chunks_created']} "
                f"embedding_batches={result['embedding_batches']}"
            )
        return 0

    raise typer.Exit(asyncio.run(run()))


@app.command()
def models(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """List configured local model aliases and availability."""

    async def run() -> int:
        settings = load_settings()
        service, provider = await _service(settings)
        try:
            response = await service.models()
        finally:
            await provider.close()
        if as_json:
            _print_json(response.model_dump())
        else:
            for model in response.models:
                typer.echo(
                    f"{model.alias}\t{model.provider}\t{model.model}\t"
                    f"{'available' if model.available else 'missing'}"
                )
        return 0

    raise typer.Exit(asyncio.run(run()))


@app.command()
def history(limit: Annotated[int, typer.Option("--limit", min=1, max=100)] = 20) -> None:
    """Show recent local request telemetry."""
    settings = load_settings()
    repo = TelemetryRepository(settings.storage.database_path, settings.storage.log_content)
    for item in repo.recent(limit):
        typer.echo(
            f"{item['created_at']}\t{item['status']}\t{item['selected_alias']}\t"
            f"{item['model']}\t{item['complexity_score']}\t{item['request_id']}"
        )


@app.command("cloud-preview")
def cloud_preview(
    prompt: Annotated[str, typer.Argument(help="Prompt to preview for cloud transmission.")],
    model: Annotated[str | None, typer.Option("--model")] = None,
    mode: Annotated[str, typer.Option("--mode")] = "cloud_direct",
    allow_cloud: Annotated[bool, typer.Option("--allow-cloud")] = False,
    allow_knowledge_cloud: Annotated[bool, typer.Option("--allow-knowledge-cloud")] = False,
    knowledge: Annotated[list[str] | None, typer.Option("--knowledge")] = None,
    knowledge_mode: Annotated[str, typer.Option("--knowledge-mode")] = "hybrid",
    knowledge_top_k: Annotated[int | None, typer.Option("--knowledge-top-k")] = None,
    sensitivity: Annotated[str, typer.Option("--sensitivity")] = "private",
    conversation: Annotated[
        str | None,
        typer.Option(
            "--conversation",
            help="Include the history of this conversation id (or 'last') in the preview.",
        ),
    ] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show redacted cloud context and policy decisions without inference."""

    async def run() -> int:
        settings = load_settings()
        service, provider = await _service(settings)
        try:
            knowledge_request = (
                KnowledgeRequest(
                    collections=knowledge,
                    mode=knowledge_mode,
                    top_k=knowledge_top_k,
                )
                if knowledge
                else None
            )
            if conversation is not None:
                from einheri.api.schemas import ConversationTurnOptions
                from einheri.orchestration.conversations import ConversationService

                conversations = ConversationService(
                    settings, _conversation_repository(settings), service
                )
                try:
                    conversation_id = _resolve_conversation_id(conversations, conversation)
                    response = await conversations.cloud_preview(
                        conversation_id,
                        ConversationTurnOptions(
                            model=model,
                            execution_mode=mode,
                            allow_cloud=allow_cloud,
                            allow_knowledge_cloud=allow_knowledge_cloud,
                            sensitivity=sensitivity,
                            knowledge=knowledge_request,
                        ),
                        content=prompt,
                    )
                except OrchestrationError as exc:
                    _print_cli_error(exc)
                    return 1
            else:
                response = await service.cloud_preview(
                    ChatRequest(
                        messages=[ChatMessage(role="user", content=prompt)],
                        force_model=model,
                        execution_mode=mode,
                        allow_cloud=allow_cloud,
                        allow_knowledge_cloud=allow_knowledge_cloud,
                        sensitivity=sensitivity,
                        knowledge=knowledge_request,
                    )
                )
        finally:
            await provider.close()
        if as_json:
            _print_json(response.model_dump())
        else:
            typer.echo(f"eligible: {response.eligible}")
            if response.reason:
                typer.echo(f"reason: {response.reason}")
            typer.echo(f"selected_alias: {response.selected_alias}")
            if response.knowledge.used:
                typer.echo(
                    "knowledge: "
                    f"{response.knowledge.evidence_selected}/"
                    f"{response.knowledge.evidence_available} evidence, "
                    f"{response.knowledge.context_chars} chars"
                )
            typer.echo(f"redacted: {response.redacted}")
            for finding in response.findings:
                typer.echo(f"finding: {finding.type} {finding.severity} x{finding.count}")
            for message in response.messages:
                typer.echo(f"{message.role}: {message.content}")
            if response.budget:
                typer.echo(
                    "budget: reservation "
                    f"${response.budget.get('reservation_usd', 0):.6f}, remaining "
                    f"${response.budget.get('remaining_daily_usd', 0):.6f}"
                )
        return 0 if response.eligible else 1

    raise typer.Exit(asyncio.run(run()))


@app.command()
def budget(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Show today's cloud budget state using UTC day boundaries."""
    settings = load_settings()
    repo = BudgetRepository(settings.storage.database_path)
    data = repo.summary(settings.budgets.daily_usd, settings.budgets.per_request_usd)
    if as_json:
        _print_json(data)
    else:
        typer.echo(f"daily limit: ${data['daily_limit_usd']:.2f}")
        typer.echo(f"spent today: ${data['spent_today_usd']:.6f}")
        typer.echo(f"active reservations: ${data['active_reservations_usd']:.6f}")
        typer.echo(f"remaining: ${data['remaining_usd']:.6f}")
        typer.echo(f"per request: ${data['per_request_limit_usd']:.2f}")


@app.command()
def usage(
    days: Annotated[int, typer.Option("--days", min=1, max=90)] = 7,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Summarize local and cloud attempt telemetry."""
    settings = load_settings()
    repo = TelemetryRepository(settings.storage.database_path, settings.storage.log_content)
    data = repo.usage_summary(days)
    if as_json:
        _print_json(data)
    else:
        for row in data["attempts"]:
            typer.echo(
                f"{row['provider']}\t{row['model_alias']}\t{row['status']}\t"
                f"count={row['count']}\ttokens={row['total_tokens'] or 0}\t"
                f"actual=${row['actual_cost_usd'] or 0:.6f}\t"
                f"reserved=${row['reserved_cost_usd'] or 0:.6f}\t"
                f"avg_ms={row['avg_latency_ms'] or 0:.0f}"
            )


@workspace_app.command("list")
def workspace_list(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """List registered workspaces."""
    settings = load_settings()
    repo = _workspace_repo(settings)
    items = repo.list_workspaces()
    if as_json:
        _print_json([item.__dict__ for item in items])
    else:
        for item in items:
            typer.echo(f"{item.name}\t{item.canonical_root}\t{item.collection_id}")


@workspace_app.command("current")
def workspace_current(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Show the workspace resolved from the current invocation directory."""
    settings = load_settings()
    item = _resolve_workspace(settings)
    if item is None:
        if as_json:
            _print_json({"workspace": None})
        else:
            typer.echo("No workspace is initialized for this directory.")
        raise typer.Exit(1)
    data = _workspace_repo(settings).status(item.workspace_id)
    if as_json:
        _print_json(data)
    else:
        typer.echo(f"{item.name}\t{item.canonical_root}")


@workspace_app.command("show")
def workspace_show(
    workspace: Annotated[str, typer.Argument(help="Workspace name, ID, or root.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show workspace status."""
    settings = load_settings()
    repo = _workspace_repo(settings)
    try:
        data = repo.status(workspace)
    except KeyError as exc:
        typer.echo("workspace not found", err=True)
        raise typer.Exit(1) from exc
    if as_json:
        _print_json(data)
    else:
        ws = data["workspace"]
        knowledge = data["knowledge"]
        last_run = data["last_run"]
        typer.echo(f"workspace: {ws['name']}")
        typer.echo(f"root: {ws['canonical_root']}")
        typer.echo(f"documents: {knowledge['documents']}")
        typer.echo(f"chunks: {knowledge['chunks']}")
        typer.echo(f"last run: {last_run['status'] if last_run else 'never'}")


@workspace_app.command("remove")
def workspace_remove(
    workspace: Annotated[str, typer.Argument(help="Workspace name, ID, or root.")],
    delete_knowledge: Annotated[bool, typer.Option("--delete-knowledge")] = False,
) -> None:
    """Remove a workspace registration. Source files are never removed."""
    settings = load_settings()
    repo = _workspace_repo(settings)
    try:
        removed = repo.remove_workspace(workspace, delete_knowledge=delete_knowledge)
    except KeyError as exc:
        typer.echo("workspace not found", err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"removed: {removed.name}")


@knowledge_app.command("collections")
def knowledge_collections(
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List knowledge collections."""
    settings = load_settings()
    service, provider = _new_knowledge_service(settings)
    try:
        collections = service.list_collections()
    finally:
        asyncio.run(provider.close())
    if as_json:
        _print_json([item.__dict__ for item in collections])
    else:
        for item in collections:
            typer.echo(f"{item.name}\t{item.collection_id}\t{item.description or ''}")


@knowledge_app.command("create")
def knowledge_create(
    name: Annotated[str, typer.Argument(help="Collection name.")],
    description: Annotated[str | None, typer.Option("--description")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Create or update a knowledge collection."""
    settings = load_settings()
    service, provider = _new_knowledge_service(settings)
    try:
        item = service.create_collection(name, description)
    finally:
        asyncio.run(provider.close())
    if as_json:
        _print_json(item.__dict__)
    else:
        typer.echo(f"{item.name}\t{item.collection_id}")


@knowledge_app.command("index")
def knowledge_index(
    collection: Annotated[str, typer.Argument(help="Collection name or ID.")],
    path: Annotated[str, typer.Argument(help="File or directory to index.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Index a local file or directory into a collection."""

    async def run() -> int:
        settings = load_settings()
        service, provider = await _knowledge_service(settings)
        try:
            result = await service.index_path(collection, path)
        except OrchestrationError as exc:
            _print_json(
                {"error": {"code": exc.code, "message": exc.message, "details": exc.details}}
            )
            return 1
        finally:
            await provider.close()
        if as_json:
            _print_json(result)
        else:
            typer.echo(
                f"indexed={result['documents_indexed']} chunks={result['chunks_created']} "
                f"skipped={result['files_skipped']} deleted={result['documents_deleted']}"
            )
        return 0

    raise typer.Exit(asyncio.run(run()))


@knowledge_app.command("refresh")
def knowledge_refresh(
    collection: Annotated[str, typer.Argument(help="Collection name or ID.")],
    path: Annotated[str | None, typer.Argument(help="File or directory to refresh.")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Refresh changed local sources for a collection."""

    async def run() -> int:
        settings = load_settings()
        service, provider = await _knowledge_service(settings)
        try:
            target = path
            if target is None:
                collection_id = service.get_collection(collection).collection_id
                roots = service.repository.source_roots(collection_id)
                if not roots:
                    typer.echo("No indexed source root is recorded for this collection.", err=True)
                    return 1
                if len(roots) > 1:
                    typer.echo(
                        "Multiple indexed roots are recorded; pass the source path explicitly.",
                        err=True,
                    )
                    return 1
                target = roots[0]
            before = service.freshness(collection, target)
            result = await service.index_path(collection, target)
            after = service.freshness(collection, target)
        except OrchestrationError as exc:
            _print_json(
                {"error": {"code": exc.code, "message": exc.message, "details": exc.details}}
            )
            return 1
        finally:
            await provider.close()
        data = {"before": before, "refresh": result, "after": after}
        if as_json:
            _print_json(data)
        else:
            typer.echo(f"before: {before['state']}")
            typer.echo(
                f"indexed={result['documents_indexed']} unchanged={result['files_unchanged']} "
                f"deleted={result['documents_deleted']} chunks={result['chunks_created']}"
            )
            typer.echo(f"after: {after['state']}")
        return 0 if after["state"] == "FRESH" else 1

    raise typer.Exit(asyncio.run(run()))


@knowledge_app.command("status")
def knowledge_status(
    collection: Annotated[str, typer.Argument(help="Collection name or ID.")],
    path: Annotated[str | None, typer.Option("--path")] = None,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show collection status."""
    settings = load_settings()
    service, provider = _new_knowledge_service(settings)
    try:
        data = service.status(collection)
        if path is not None:
            data["freshness"] = service.freshness(collection, path)
    except OrchestrationError as exc:
        _print_json({"error": {"code": exc.code, "message": exc.message, "details": exc.details}})
        raise typer.Exit(1) from exc
    finally:
        asyncio.run(provider.close())
    if as_json:
        _print_json(data)
    else:
        typer.echo(f"{data['name']}: documents={data['documents']} chunks={data['chunks']}")
        typer.echo(f"embedding_dimension: {data['embedding_dimension']}")
        typer.echo(f"freshness: {data['freshness']['state']}")
        if data["freshness"]["state"] != "FRESH":
            typer.echo(data["freshness"]["summary"])


@knowledge_app.command("search")
def knowledge_search(
    collection: Annotated[str, typer.Argument(help="Collection name or ID.")],
    query: Annotated[str, typer.Argument(help="Search query.")],
    mode: Annotated[str, typer.Option("--mode")] = "hybrid",
    top_k: Annotated[int, typer.Option("--top-k", min=1, max=50)] = 5,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Search a knowledge collection."""

    async def run() -> int:
        settings = load_settings()
        service, provider = await _knowledge_service(settings)
        try:
            results = await service.search(collection, query, top_k=top_k, mode=mode)
        except OrchestrationError as exc:
            _print_json(
                {"error": {"code": exc.code, "message": exc.message, "details": exc.details}}
            )
            return 1
        finally:
            await provider.close()
        if as_json:
            _print_json([item.__dict__ for item in results])
        else:
            for item in results:
                line = ""
                if item.start_line is not None:
                    line = f":{item.start_line}"
                    if item.end_line and item.end_line != item.start_line:
                        line = f"{line}-{item.end_line}"
                typer.echo(f"{item.score:.3f}\t{item.method}\t{item.display_name}{line}")
                typer.echo(item.text[:240].replace("\n", " "))
        return 0

    raise typer.Exit(asyncio.run(run()))


@knowledge_app.command("eval")
def knowledge_eval(
    collection: Annotated[str, typer.Argument(help="Collection name or ID.")],
    mode: Annotated[str, typer.Option("--mode")] = "all",
    top_k: Annotated[int, typer.Option("--top-k", min=1, max=20)] = 10,
    final_top_k: Annotated[int, typer.Option("--final-top-k", min=1, max=10)] = 3,
    final_context_chars: Annotated[
        int,
        typer.Option("--final-context-chars", min=500, max=64000),
    ] = INTERACTIVE_GROUNDED_CONTEXT_CHARS,
    final_max_chunks_per_source: Annotated[
        int | None,
        typer.Option("--final-max-chunks-per-source", min=1, max=50),
    ] = INTERACTIVE_GROUNDED_MAX_CHUNKS_PER_SOURCE,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Run the small Einheri retrieval diagnostic set."""

    async def run() -> int:
        settings = load_settings()
        service, provider = await _knowledge_service(settings)
        try:
            from einheri.evaluation.retrieval import evaluate_retrieval

            selected_modes = None if mode == "all" else [mode]
            report = await evaluate_retrieval(
                service,
                collection,
                raw_top_k=top_k,
                final_top_k=final_top_k,
                final_context_chars=final_context_chars,
                final_max_chunks_per_source=final_max_chunks_per_source,
                modes=selected_modes,
            )
        except OrchestrationError as exc:
            _print_json(
                {"error": {"code": exc.code, "message": exc.message, "details": exc.details}}
            )
            return 1
        finally:
            await provider.close()
        if as_json:
            _print_json(report)
        else:
            for item in report:
                typer.echo(f"{item['id']}: {item['query']}")
                for stage_name, stage in item["stages"].items():
                    counts = stage["counts"]
                    suffix = ""
                    if stage_name == "final_context":
                        suffix = (
                            f" selected={stage['evidence_selected']} chars={stage['context_chars']}"
                        )
                    typer.echo(
                        f"  {stage_name}: relevant={counts['relevant']} "
                        f"partial={counts['partially_relevant']} noise={counts['noise']}"
                        f"{suffix}"
                    )
                    for result in stage["results"]:
                        typer.echo(
                            f"    {result['rank']}. "
                            f"{result['classification']}\t{result['display_name']}"
                        )
        return 0

    raise typer.Exit(asyncio.run(run()))


@knowledge_app.command("source-status")
def knowledge_source_status(
    collection: Annotated[str, typer.Argument(help="Collection name or ID.")],
    path: Annotated[str, typer.Argument(help="Source file path.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show whether a source file is indexed in a collection."""
    settings = load_settings()
    service, provider = _new_knowledge_service(settings)
    try:
        data = service.source_status(collection, path)
    except OrchestrationError as exc:
        _print_json({"error": {"code": exc.code, "message": exc.message, "details": exc.details}})
        raise typer.Exit(1) from exc
    finally:
        asyncio.run(provider.close())
    if as_json:
        _print_json(data)
    else:
        typer.echo(f"indexed: {data['indexed']}")
        typer.echo(f"path: {data['path']}")
        if data["indexed"]:
            typer.echo(f"display_name: {data['display_name']}")
            typer.echo(f"chunks: {data['chunks']}")
            typer.echo(f"missing: {data['missing']}")


@knowledge_app.command("delete")
def knowledge_delete(
    collection: Annotated[str, typer.Argument(help="Collection name or ID.")],
) -> None:
    """Delete a knowledge collection."""
    settings = load_settings()
    service, provider = _new_knowledge_service(settings)
    try:
        service.delete_collection(collection)
    except OrchestrationError as exc:
        _print_json({"error": {"code": exc.code, "message": exc.message, "details": exc.details}})
        raise typer.Exit(1) from exc
    finally:
        asyncio.run(provider.close())
    typer.echo(f"deleted: {collection}")


@app.command()
def doctor(as_json: Annotated[bool, typer.Option("--json")] = False) -> None:
    """Run local environment diagnostics."""

    async def run() -> int:
        try:
            settings = load_settings()
        except Exception as exc:
            typer.echo(f"config: failed: {exc}", err=True)
            return 1
        paths = default_paths()
        checks: list[dict] = [
            {
                "name": "Python",
                "status": "PASS",
                "detail": platform.python_version(),
                "fix": None,
            },
            {
                "name": "Profile",
                "status": "PASS",
                "detail": settings.profile,
                "fix": None,
            },
            {
                "name": "Config",
                "status": "PASS",
                "detail": str(paths.config_file),
                "fix": None,
            },
            {
                "name": "Data root",
                "status": "PASS",
                "detail": str(paths.data_dir),
                "fix": None,
            },
            {
                "name": "Cache root",
                "status": "PASS",
                "detail": str(paths.cache_dir),
                "fix": None,
            },
        ]
        db_ok = check_writable(settings.storage.database_path)
        checks.append(
            {
                "name": "SQLite",
                "status": "PASS" if db_ok else "FAIL",
                "detail": str(settings.storage.database_path),
                "fix": "Check database directory permissions.",
            }
        )

        from einheri.providers.ollama import OllamaProvider

        provider = OllamaProvider(str(settings.ollama.base_url), settings.ollama.timeout_seconds)
        try:
            health = await provider.health()
            checks.append(
                {
                    "name": "Ollama",
                    "status": "PASS" if health.reachable else "FAIL",
                    "detail": str(settings.ollama.base_url),
                    "fix": "Start Ollama and verify the configured local URL.",
                }
            )
            available = {model.name for model in health.models}
            for required in (settings.models.lightweight, settings.models.general):
                ok = required in available
                checks.append(
                    {
                        "name": f"Model {required}",
                        "status": "PASS" if ok else "WARN",
                        "detail": "available" if ok else "missing",
                        "fix": f"ollama pull {required}",
                    }
                )
            embed_ok = settings.models.embedding in available
            checks.append(
                {
                    "name": "Embedding model",
                    "status": "PASS" if embed_ok else "WARN",
                    "detail": settings.models.embedding,
                    "fix": f"ollama pull {settings.models.embedding}",
                }
            )
            workspace = _resolve_workspace(settings)
            if workspace:
                workspace_status = _workspace_repo(settings).status(workspace.workspace_id)
                knowledge = workspace_status["knowledge"]
                last_run = workspace_status["last_run"]
                checks.append(
                    {
                        "name": "Workspace",
                        "status": "PASS",
                        "detail": workspace.name,
                        "fix": None,
                    }
                )
                checks.append(
                    {
                        "name": "Knowledge",
                        "status": "PASS" if knowledge["chunks"] else "WARN",
                        "detail": (
                            f"{knowledge['documents']} documents, {knowledge['chunks']} chunks"
                        ),
                        "fix": "ein index",
                    }
                )
                checks.append(
                    {
                        "name": "Last index",
                        "status": (
                            "PASS" if last_run and last_run["status"] == "completed" else "WARN"
                        ),
                        "detail": last_run["status"] if last_run else "never",
                        "fix": "ein index",
                    }
                )
            else:
                checks.append(
                    {
                        "name": "Workspace",
                        "status": "WARN",
                        "detail": "unregistered",
                        "fix": "ein init",
                    }
                )
            from einheri.knowledge.service import KnowledgeService

            service = KnowledgeService(
                settings,
                KnowledgeRepository(settings.storage.database_path),
                provider,
            )
            from einheri.mcp_gateway.tools import import_mcp_tools
            from einheri.tools.builtins import build_tool_registry

            registry = build_tool_registry(settings, _workspace_repo(settings), service, provider)
            await import_mcp_tools(settings, registry)
            checks.append(
                {
                    "name": "Tool registry",
                    "status": "PASS" if registry.list() else "FAIL",
                    "detail": f"{len(registry.list())} tools",
                    "fix": None,
                }
            )
            checks.append(
                {
                    "name": "Tool runtime",
                    "status": "PASS" if settings.tools.enabled else "WARN",
                    "detail": "enabled" if settings.tools.enabled else "disabled",
                    "fix": "Set EINHERI_TOOLS_ENABLED=true",
                }
            )
            approval_store_ok = True
            try:
                ToolApprovalRepository(settings.storage.database_path).recent(1)
            except Exception:
                approval_store_ok = False
            checks.append(
                {
                    "name": "Approval storage",
                    "status": "PASS" if approval_store_ok else "FAIL",
                    "detail": "reachable" if approval_store_ok else "unreachable",
                    "fix": "Check SQLite approval table initialization.",
                }
            )
            mutating_tools = [spec.name for spec in registry.list() if spec.risk == "MUTATING"]
            checks.append(
                {
                    "name": "Mutation policy",
                    "status": "PASS" if mutating_tools and settings.tools.enabled else "WARN",
                    "detail": (
                        f"approval required for {', '.join(mutating_tools)}"
                        if mutating_tools
                        else "no mutating tools registered"
                    ),
                    "fix": "Verify workspace.patch registration.",
                }
            )
            checks.append(
                {
                    "name": "Workspace security",
                    "status": "PASS",
                    "detail": "shared path policy loaded",
                    "fix": None,
                }
            )
        finally:
            await provider.close()
        if settings.profile == "offline" or not settings.cloud.enabled:
            checks.append(
                {
                    "name": "Cloud escalation",
                    "status": "PASS",
                    "detail": "disabled",
                    "fix": None,
                }
            )
        else:
            from einheri.providers.litellm import LiteLLMProvider

            cloud = LiteLLMProvider(
                str(settings.cloud.gateway_url),
                settings.cloud.gateway_key or "",
                settings.cloud.gateway_timeout_seconds,
            )
            try:
                health = await cloud.health()
                checks.append(
                    {
                        "name": "LiteLLM",
                        "status": "PASS" if health.reachable else "FAIL",
                        "detail": str(settings.cloud.gateway_url),
                        "fix": "Start the configured LiteLLM gateway.",
                    }
                )
                aliases = {model.name for model in health.models}
                for alias in settings.cloud_model_aliases:
                    ok = alias in aliases
                    checks.append(
                        {
                            "name": f"Cloud alias {alias}",
                            "status": "PASS" if ok else "WARN",
                            "detail": "available" if ok else "missing",
                            "fix": "Check LiteLLM model aliases.",
                        }
                    )
            finally:
                await cloud.close()
        if any(item["status"] == "FAIL" for item in checks):
            overall = "FAIL"
        elif any(item["status"] == "WARN" for item in checks):
            overall = "WARN"
        else:
            overall = "PASS"
        if as_json:
            _print_json({"status": overall, "checks": checks})
        else:
            typer.echo(f"Doctor: {overall}")
            for item in checks:
                typer.echo(f"{item['name']:<22} {item['status']}")
                typer.echo(f"  {item['detail']}")
                if item["status"] != "PASS" and item.get("fix"):
                    typer.echo("  Fix:")
                    typer.echo(f"    {item['fix']}")
        return 0 if overall in {"PASS", "WARN"} else 1

    raise typer.Exit(asyncio.run(run()))


async def _benchmark_conversation(
    settings: Settings,
    service,
    prompt: str,
    *,
    turns: int,
    model: str | None,
    max_tokens: int,
    knowledge_request,
) -> dict:
    from einheri.api.schemas import ConversationTurnOptions
    from einheri.orchestration.conversations import ConversationService
    from einheri.storage.conversations import ConversationRepository

    conversations = ConversationService(settings, ConversationRepository.in_memory(), service)
    conversation_id = conversations.create(model_alias=model).conversation_id
    options = ConversationTurnOptions(
        model=model,
        temperature=0,
        max_tokens=max_tokens,
        knowledge=knowledge_request,
    )
    rows: list[dict] = []
    for index in range(turns):
        content = (
            prompt if index == 0 else BENCHMARK_FOLLOW_UPS[(index - 1) % len(BENCHMARK_FOLLOW_UPS)]
        )
        turn_started = time.perf_counter()
        turn = conversations.start_turn(
            conversation_id,
            options,
            content=content,
            request_id=f"cli-benchmark-{index + 1}",
            extra_metadata={"benchmark": True},
        )
        response: dict | None = None
        error: dict | None = None
        async for event in turn.events():
            if event.get("event") == "response.completed":
                response = event.get("response")
            elif event.get("event") == "response.error":
                error = event.get("error")
        row: dict = {
            "turn": index + 1,
            "history_sent": turn.history.sent,
            "history_dropped": turn.history.dropped,
            "wall_ms": int((time.perf_counter() - turn_started) * 1000),
        }
        if error is not None or not isinstance(response, dict):
            row["error"] = error
            rows.append(row)
            return {"success": False, "turns": rows}
        timing = response.get("timing") or {}
        row.update(
            {
                "model_alias": response.get("model_alias"),
                "first_token_ms": timing.get("first_token_ms"),
                "total_ms": timing.get("total_ms"),
                "ollama_prompt_eval_count": timing.get("ollama_prompt_eval_count"),
                "ollama_prompt_eval_duration_ms": timing.get("ollama_prompt_eval_duration_ms"),
                "ollama_eval_count": timing.get("ollama_eval_count"),
                "ollama_load_duration_ms": timing.get("ollama_load_duration_ms"),
            }
        )
        rows.append(row)
    return {"success": True, "turns": rows}


CHAT_HELP = """Commands:
  /help          Show this help.
  /new           Start a new conversation.
  /retry         Regenerate the last reply. The previous reply stays as a branch.
  /edit TEXT     Replace your last message with TEXT. The original stays as a branch.
  /title TEXT    Rename this conversation.
  /id            Show the conversation id.
  /exit          Leave the chat. Ctrl-D also works.
Ctrl-C while a reply is streaming stops it and keeps the partial text."""

CHAT_PLAIN_MAX_TOKENS = 512
BENCHMARK_FOLLOW_UPS = (
    "Add one more relevant detail in one sentence.",
    "What is the main trade-off? One sentence.",
    "Give one practical example in one sentence.",
    "Summarize our conversation in two short sentences.",
)


def _conversation_repository(settings: Settings):
    from einheri.storage.conversations import ConversationRepository

    return ConversationRepository(settings.storage.database_path)


def _conversation_admin(settings: Settings):
    from einheri.orchestration.conversations import ConversationService

    return ConversationService(settings, _conversation_repository(settings))


def _resolve_conversation_id(conversations, reference: str) -> str:
    if reference == "last":
        items, _ = conversations.list(limit=1)
        if not items:
            raise OrchestrationError("CONVERSATION_NOT_FOUND", "There are no conversations yet.")
        return items[0].conversation_id
    return conversations.get(reference).conversation_id


def _print_cli_error(exc: OrchestrationError) -> None:
    _print_json(
        {
            "error": {
                "code": exc.code,
                "message": exc.message,
                "request_id": "cli",
                "details": exc.details,
            }
        }
    )


async def _run_chat_turn(conversations, conversation_id: str, options, **turn_args):
    import signal
    from uuid import uuid4

    try:
        turn = conversations.start_turn(
            conversation_id,
            options,
            request_id=f"cli-chat-{uuid4()}",
            **turn_args,
        )
    except OrchestrationError as exc:
        typer.echo(f"error: {exc.code}: {exc.message}", err=True)
        return None
    loop = asyncio.get_running_loop()
    handler_installed = False
    try:
        loop.add_signal_handler(signal.SIGINT, turn.cancel)
        handler_installed = True
    except (NotImplementedError, RuntimeError, ValueError):
        pass
    try:
        async for event in turn.events():
            name = event.get("event")
            if name == "conversation.turn.started":
                history = event.get("history") or {}
                if history.get("dropped"):
                    typer.echo(
                        f"history: sent {history.get('sent')} of "
                        f"{history.get('available')} earlier messages",
                        err=True,
                    )
            elif name == "knowledge.status":
                info = event.get("knowledge")
                if isinstance(info, dict):
                    typer.echo(
                        f"knowledge: {info.get('evidence_selected', 0)}/"
                        f"{info.get('evidence_available', 0)} evidence",
                        err=True,
                    )
            elif name == "tool.completed":
                tool = event.get("tool")
                if isinstance(tool, dict):
                    typer.echo(
                        f"tool: {tool.get('tool_name')} status: {tool.get('status')}", err=True
                    )
            elif name == "response.delta":
                typer.echo(event.get("delta") or "", nl=False)
            elif name == "response.error":
                error = event.get("error") or {}
                typer.echo(f"\nerror: {error.get('code')}: {error.get('message')}", err=True)
            elif name == "conversation.turn.cancelled":
                typer.echo("\n[stopped]", err=True)
    finally:
        if handler_installed:
            loop.remove_signal_handler(signal.SIGINT)
    typer.echo("")
    return turn.assistant_message


@app.command()
def chat(
    new: Annotated[bool, typer.Option("--new", help="Start a new conversation.")] = False,
    resume: Annotated[
        str | None,
        typer.Option("--resume", help="Conversation id to continue, or 'last'."),
    ] = None,
    model: Annotated[str | None, typer.Option("--model")] = None,
    mode: Annotated[str, typer.Option("--mode")] = "local_only",
    allow_cloud: Annotated[bool, typer.Option("--allow-cloud")] = False,
    allow_knowledge_cloud: Annotated[bool, typer.Option("--allow-knowledge-cloud")] = False,
    knowledge: Annotated[list[str] | None, typer.Option("--knowledge")] = None,
    no_knowledge: Annotated[bool, typer.Option("--no-knowledge")] = False,
    sensitivity: Annotated[str, typer.Option("--sensitivity")] = "private",
    tools: Annotated[bool, typer.Option("--tools")] = False,
    allow_mutations: Annotated[
        bool,
        typer.Option(
            "--allow-mutations",
            help="Expose mutating tools; every mutation still requires approval.",
        ),
    ] = False,
    temperature: Annotated[float | None, typer.Option("--temperature")] = None,
    max_tokens: Annotated[int | None, typer.Option("--max-tokens", min=1)] = None,
) -> None:
    """Interactive chat that keeps conversation history (`ein ask` stays one-shot)."""

    async def run() -> int:
        from einheri.api.schemas import ConversationTurnOptions
        from einheri.orchestration.conversations import ConversationService
        from einheri.storage.conversations import ConversationRepository

        if new and resume:
            typer.echo("--new cannot be combined with --resume", err=True)
            return 2
        if no_knowledge and knowledge:
            typer.echo("--no-knowledge cannot be combined with --knowledge", err=True)
            return 2
        settings = load_settings()
        persistent = settings.conversations.enabled
        repository = (
            ConversationRepository(settings.storage.database_path)
            if persistent
            else ConversationRepository.in_memory()
        )
        if not persistent:
            if resume:
                typer.echo(
                    "Conversation history is disabled (EINHERI_CONVERSATIONS_ENABLED=false); "
                    "nothing to resume.",
                    err=True,
                )
                return 1
            typer.echo(
                "Conversation history is disabled (EINHERI_CONVERSATIONS_ENABLED=false). "
                "This chat is kept in memory only and is not saved.",
                err=True,
            )
        workspace = None if knowledge or no_knowledge else _resolve_workspace(settings)
        selected_knowledge = knowledge
        if workspace is not None:
            freshness_service, freshness_provider = _new_knowledge_service(settings)
            try:
                freshness = freshness_service.freshness(
                    workspace.collection_id, workspace.canonical_root
                )
            finally:
                await freshness_provider.close()
            if freshness["state"] in {"STALE", "ERROR"}:
                typer.echo(
                    "Workspace knowledge is not fresh; chatting without it. "
                    "Run `ein index` to refresh.",
                    err=True,
                )
            else:
                selected_knowledge = [workspace.collection_id]
        knowledge_request = (
            KnowledgeRequest(
                collections=selected_knowledge,
                top_k=INTERACTIVE_GROUNDED_TOP_K,
                context_max_chars=INTERACTIVE_GROUNDED_CONTEXT_CHARS,
                max_chunks_per_source=INTERACTIVE_GROUNDED_MAX_CHUNKS_PER_SOURCE,
            )
            if selected_knowledge and not no_knowledge
            else None
        )
        option_values: dict = {
            "model": model,
            "execution_mode": mode,
            "allow_cloud": allow_cloud,
            "allow_knowledge_cloud": allow_knowledge_cloud,
            "sensitivity": sensitivity,
            "knowledge": knowledge_request,
            "tools_enabled": tools,
            "allow_mutations": allow_mutations,
            "max_tokens": max_tokens
            or (INTERACTIVE_GROUNDED_MAX_TOKENS if knowledge_request else CHAT_PLAIN_MAX_TOKENS),
        }
        if temperature is not None:
            option_values["temperature"] = temperature
        try:
            options = ConversationTurnOptions(**option_values)
        except ValidationError as exc:
            typer.echo(f"Invalid chat options: {exc.errors(include_input=False)}", err=True)
            return 2
        extra_metadata: dict = {"client_surface": "cli_chat"}
        if workspace is not None:
            extra_metadata.update(
                {
                    "workspace_id": workspace.workspace_id,
                    "caller_cwd": _invocation_cwd().as_posix(),
                }
            )
        service, provider = await _service(
            settings,
            include_knowledge=knowledge_request is not None,
            include_tools=tools,
        )
        conversations = ConversationService(settings, repository, service)
        try:
            try:
                if resume:
                    conversation_id = _resolve_conversation_id(conversations, resume)
                    conversation = conversations.get(conversation_id)
                    typer.echo(
                        f"Resuming: {conversation.title or '(untitled)'} [{conversation_id}]",
                        err=True,
                    )
                    for message in conversations.messages(conversation_id)[-2:]:
                        typer.echo(f"{message.role}> {message.content}")
                else:
                    conversation_id = conversations.create(
                        workspace_id=(
                            workspace.workspace_id if workspace is not None and persistent else None
                        ),
                        model_alias=model,
                    ).conversation_id
            except OrchestrationError as exc:
                _print_cli_error(exc)
                return 1
            typer.echo("Type /help for commands, /exit to leave.", err=True)
            while True:
                try:
                    line = input("you> ")
                except (EOFError, KeyboardInterrupt):
                    typer.echo("")
                    break
                text = line.strip()
                if not text:
                    continue
                if text.startswith("/"):
                    command, _, argument = text.partition(" ")
                    argument = argument.strip()
                    if command in {"/exit", "/quit"}:
                        break
                    if command == "/help":
                        typer.echo(CHAT_HELP)
                    elif command == "/id":
                        typer.echo(conversation_id)
                    elif command == "/new":
                        conversation_id = conversations.create(
                            workspace_id=(
                                workspace.workspace_id
                                if workspace is not None and persistent
                                else None
                            ),
                            model_alias=model,
                        ).conversation_id
                        typer.echo(f"New conversation [{conversation_id}]", err=True)
                    elif command == "/title":
                        if not argument:
                            typer.echo("Usage: /title TEXT", err=True)
                            continue
                        conversations.update(conversation_id, title=argument)
                    elif command == "/retry":
                        branch = conversations.messages(conversation_id)
                        if not branch:
                            typer.echo("Nothing to retry yet.", err=True)
                            continue
                        typer.echo("assistant> ", nl=False)
                        await _run_chat_turn(
                            conversations,
                            conversation_id,
                            options,
                            regenerate=branch[-1].message_id,
                            extra_metadata=extra_metadata,
                        )
                    elif command == "/edit":
                        if not argument:
                            typer.echo("Usage: /edit TEXT", err=True)
                            continue
                        users = [
                            message
                            for message in conversations.messages(conversation_id)
                            if message.role == "user"
                        ]
                        if not users:
                            typer.echo("Nothing to edit yet.", err=True)
                            continue
                        typer.echo("assistant> ", nl=False)
                        await _run_chat_turn(
                            conversations,
                            conversation_id,
                            options,
                            content=argument,
                            edit_of=users[-1].message_id,
                            extra_metadata=extra_metadata,
                        )
                    else:
                        typer.echo(f"Unknown command {command}. Type /help.", err=True)
                    continue
                typer.echo("assistant> ", nl=False)
                await _run_chat_turn(
                    conversations,
                    conversation_id,
                    options,
                    content=text,
                    extra_metadata=extra_metadata,
                )
        finally:
            await provider.close()
        if persistent:
            typer.echo(
                f"Saved conversation {conversation_id}. "
                f"Resume with: ein chat --resume {conversation_id}",
                err=True,
            )
        return 0

    raise typer.Exit(asyncio.run(run()))


@conversations_app.command("list")
def conversations_list(
    limit: Annotated[int, typer.Option("--limit", min=1, max=100)] = 20,
    archived: Annotated[bool, typer.Option("--archived", help="List archived ones.")] = False,
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """List stored conversations, pinned first, most recent next."""
    conversations = _conversation_admin(load_settings())
    items, next_cursor = conversations.list(limit=limit, archived=archived)
    if as_json:
        _print_json(
            {"conversations": [item.to_dict() for item in items], "next_cursor": next_cursor}
        )
        return
    for item in items:
        pin = "*" if item.pinned else " "
        typer.echo(
            f"{item.conversation_id} {pin} {item.updated_at[:19]} "
            f"{item.message_count:>4} msgs  {item.title or '(untitled)'}"
        )


@conversations_app.command("show")
def conversations_show(
    conversation: Annotated[str, typer.Argument(help="Conversation id, or 'last'.")],
    as_json: Annotated[bool, typer.Option("--json")] = False,
) -> None:
    """Show the active branch of a conversation."""
    conversations = _conversation_admin(load_settings())
    try:
        conversation_id = _resolve_conversation_id(conversations, conversation)
        item = conversations.get(conversation_id)
        messages = conversations.messages(conversation_id)
    except OrchestrationError as exc:
        _print_cli_error(exc)
        raise typer.Exit(1) from exc
    if as_json:
        _print_json(
            {
                "conversation": item.to_dict(),
                "messages": [message.to_dict() for message in messages],
            }
        )
        return
    typer.echo(f"{item.title or '(untitled)'} [{item.conversation_id}]")
    for message in messages:
        status = "" if message.status == "complete" else f" ({message.status})"
        branches = (
            f" [branch {message.sibling_ids.index(message.message_id) + 1}"
            f"/{len(message.sibling_ids)}]"
            if len(message.sibling_ids) > 1
            else ""
        )
        typer.echo(f"\n{message.role}{status}{branches}>")
        typer.echo(message.content)


@conversations_app.command("rename")
def conversations_rename(
    conversation: Annotated[str, typer.Argument(help="Conversation id, or 'last'.")],
    title: Annotated[str, typer.Argument(help="New title.")],
) -> None:
    """Rename a conversation."""
    conversations = _conversation_admin(load_settings())
    try:
        conversation_id = _resolve_conversation_id(conversations, conversation)
        if not title.strip():
            raise OrchestrationError("INVALID_REQUEST", "Title cannot be blank.")
        item = conversations.update(conversation_id, title=title.strip())
    except OrchestrationError as exc:
        _print_cli_error(exc)
        raise typer.Exit(1) from exc
    typer.echo(f"{item.conversation_id} {item.title}")


@conversations_app.command("delete")
def conversations_delete(
    conversation: Annotated[str | None, typer.Argument(help="Conversation id, or 'last'.")] = None,
    delete_all: Annotated[bool, typer.Option("--all", help="Delete every conversation.")] = False,
    yes: Annotated[bool, typer.Option("--yes", help="Confirm the hard delete.")] = False,
) -> None:
    """Permanently delete a conversation, or all of them with --all."""
    if (conversation is None) == (not delete_all):
        typer.echo("Give a conversation id or --all.", err=True)
        raise typer.Exit(2)
    if not yes:
        typer.echo(
            "Deletion is permanent. Re-run with --yes to confirm. "
            "Existing backups still contain the text.",
            err=True,
        )
        raise typer.Exit(2)
    conversations = _conversation_admin(load_settings())
    try:
        if delete_all:
            count = conversations.delete_all()
            typer.echo(f"deleted {count} conversations")
            return
        conversation_id = _resolve_conversation_id(conversations, conversation or "")
        conversations.delete(conversation_id)
    except OrchestrationError as exc:
        _print_cli_error(exc)
        raise typer.Exit(1) from exc
    typer.echo(f"deleted {conversation_id}")


@conversations_app.command("export")
def conversations_export(
    conversation: Annotated[str, typer.Argument(help="Conversation id, or 'last'.")],
    export_format: Annotated[
        str, typer.Option("--format", help="json (all branches) or markdown (active branch).")
    ] = "markdown",
    output: Annotated[Path | None, typer.Option("--output", "-o")] = None,
) -> None:
    """Export a conversation as JSON or Markdown."""
    conversations = _conversation_admin(load_settings())
    try:
        conversation_id = _resolve_conversation_id(conversations, conversation)
        exported = conversations.export(conversation_id, export_format)
    except OrchestrationError as exc:
        _print_cli_error(exc)
        raise typer.Exit(1) from exc
    text = exported if isinstance(exported, str) else json.dumps(exported, indent=2) + "\n"
    if output is None:
        typer.echo(text, nl=False)
        return
    descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    typer.echo(str(output), err=True)


if __name__ == "__main__":
    app()

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm
from mcp import Client
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.client.streamable_http import create_mcp_http_client, streamable_http_client
from pydantic import BaseModel
from typer.testing import CliRunner

from einheri.cli import main as cli_main
from einheri.config import Settings
from einheri.knowledge.service import KnowledgeService
from einheri.mcp_server.auth import build_token_verifier, sign_test_jwt
from einheri.mcp_server.authorization import McpClientAuthorizationService
from einheri.mcp_server.exports import McpServerExportError, McpServerExportService
from einheri.mcp_server.models import (
    MCP_EXPORT_BACKEND_NOT_SUPPORTED,
    MCP_EXPORT_RISK_NOT_SUPPORTED,
)
from einheri.mcp_server.server import (
    McpServerHttpConfigError,
    _default_allowed_origins,
    validate_http_bind,
)
from einheri.storage.knowledge import KnowledgeRepository
from einheri.storage.mcp_server import (
    McpServerExportRepository,
    McpServerGrantRepository,
    McpServerPrincipalRepository,
)
from einheri.storage.tools import ToolExecutionRepository
from einheri.storage.workspace import WorkspaceRepository
from einheri.tools.builtins import build_tool_registry
from einheri.tools.models import ToolDefinition, ToolRisk, ToolSpec
from einheri.tools.registry import ToolRegistry
from tests.fixtures.fakes import FakeProvider


def _settings(tmp_path: Path) -> Settings:
    return Settings(storage={"database_path": tmp_path / "ai.db"})


def _http_settings(tmp_path: Path, port: int, secret_env: str = "MCP_TEST_SECRET") -> Settings:
    return Settings(
        storage={"database_path": tmp_path / "ai.db"},
        mcp_server_auth={
            "enabled": True,
            "verifier_mode": "dev_hs256",
            "issuer_url": "http://auth.test.local",
            "resource_url": f"http://127.0.0.1:{port}/mcp",
            "required_scopes": ["mcp:read"],
            "jwt_hs256_secret_env": secret_env,
            "allowed_origins": [f"http://127.0.0.1:{port}", "http://localhost:*"],
            "allowed_hosts": ["127.0.0.1:*", "localhost:*"],
            "max_request_body_bytes": 4096,
            "max_concurrent_tool_calls": 4,
        },
    )


def _jwks_http_settings(
    tmp_path: Path,
    port: int,
    *,
    jwks_url: str,
    issuer_url: str = "http://auth.test.local",
    resource_url: str | None = None,
) -> Settings:
    return Settings(
        storage={"database_path": tmp_path / "ai.db"},
        mcp_server_auth={
            "enabled": True,
            "verifier_mode": "jwks",
            "issuer_url": issuer_url,
            "resource_url": resource_url or f"http://127.0.0.1:{port}/mcp",
            "required_scopes": ["mcp:read"],
            "jwks_url": jwks_url,
            "jwks_algorithms": ["RS256"],
            "jwks_cache_ttl_seconds": 300,
            "jwks_timeout_seconds": 2,
            "allowed_origins": [f"http://127.0.0.1:{port}", "http://localhost:*"],
            "allowed_hosts": ["127.0.0.1:*", "localhost:*"],
            "max_request_body_bytes": 4096,
            "max_concurrent_tool_calls": 4,
        },
    )


def _workspace(settings: Settings, root: Path):
    root.mkdir()
    collection = KnowledgeRepository(settings.storage.database_path).create_collection("phase5a")
    return WorkspaceRepository(settings.storage.database_path).create_workspace(
        name="phase5a",
        canonical_root=root,
        collection_id=collection.collection_id,
    )


def _git_workspace(settings: Settings, root: Path):
    workspace = _workspace(settings, root)
    (root / "README.md").write_text("phase5b\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True, text=True)
    subprocess.run(
        ["git", "add", "README.md"], cwd=root, check=True, capture_output=True, text=True
    )
    subprocess.run(
        [
            "git",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "user.name=Tester",
            "commit",
            "-m",
            "init",
        ],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    return workspace


def _registry(settings: Settings) -> ToolRegistry:
    knowledge = KnowledgeService(
        settings,
        KnowledgeRepository(settings.storage.database_path),
        FakeProvider(),
    )
    return build_tool_registry(
        settings,
        WorkspaceRepository(settings.storage.database_path),
        knowledge,
        FakeProvider(),
    )


def _service(settings: Settings) -> McpServerExportService:
    return McpServerExportService(
        McpServerExportRepository(settings.storage.database_path),
        _registry(settings),
    )


def _authz_service(settings: Settings) -> McpClientAuthorizationService:
    return McpClientAuthorizationService(
        McpServerPrincipalRepository(settings.storage.database_path),
        McpServerGrantRepository(settings.storage.database_path),
        McpServerExportRepository(settings.storage.database_path),
        ToolExecutionRepository(settings.storage.database_path),
        _registry(settings),
    )


def _grant_test_client(
    settings: Settings,
    *tool_names: str,
    alias: str = "phase5b-client",
    client_id: str = "phase5b-client",
) -> None:
    auth = settings.mcp_server_auth
    assert auth.issuer_url is not None
    service = _authz_service(settings)
    service.create_client(alias=alias, issuer=str(auth.issuer_url), client_id=client_id)
    for tool_name in tool_names:
        service.grant_tool(alias, tool_name)


def _project_root() -> Path:
    return Path(__file__).resolve().parents[2]


def _python_command() -> str:
    return (_project_root() / ".venv" / "bin" / "python").as_posix()


def _stdio_env(settings: Settings) -> dict[str, str]:
    env = os.environ.copy()
    env["EINHERI_DATABASE_PATH"] = str(settings.storage.database_path)
    env["UV_CACHE_DIR"] = "/tmp/einheri-uv-cache"
    env.pop("EINHERI_MCP_SERVERS_JSON", None)
    env.pop("OPENAI_API_KEY", None)
    return env


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _token(
    settings: Settings,
    secret: str,
    *,
    scopes: list[str] | None = None,
    audience: str | None = None,
    expires_in: int = 300,
    subject: str = "phase5b-subject",
    client_id: str = "phase5b-client",
) -> str:
    auth = settings.mcp_server_auth
    assert auth.issuer_url is not None
    assert auth.resource_url is not None
    return sign_test_jwt(
        secret=secret,
        issuer=str(auth.issuer_url),
        audience=audience or str(auth.resource_url),
        scopes=scopes if scopes is not None else ["mcp:read"],
        expires_in=expires_in,
        subject=subject,
        client_id=client_id,
    )


def _start_http_server(
    settings: Settings,
    workspace,
    port: int,
    secret: str | None = None,
) -> subprocess.Popen:
    env = _stdio_env(settings)
    if secret is not None:
        env["MCP_TEST_SECRET"] = secret
    auth = settings.mcp_server_auth
    env["EINHERI_MCP_SERVER_AUTH_ENABLED"] = str(auth.enabled).lower()
    env["EINHERI_MCP_SERVER_VERIFIER_MODE"] = auth.verifier_mode
    if auth.issuer_url:
        env["EINHERI_MCP_SERVER_ISSUER_URL"] = str(auth.issuer_url)
    if auth.resource_url:
        env["EINHERI_MCP_SERVER_RESOURCE_URL"] = str(auth.resource_url)
    env["EINHERI_MCP_SERVER_REQUIRED_SCOPES"] = ",".join(auth.required_scopes)
    if auth.jwt_hs256_secret_env:
        env["EINHERI_MCP_SERVER_JWT_HS256_SECRET_ENV"] = auth.jwt_hs256_secret_env
    if auth.jwks_url:
        env["EINHERI_MCP_SERVER_JWKS_URL"] = str(auth.jwks_url)
    env["EINHERI_MCP_SERVER_JWKS_ALGORITHMS"] = ",".join(auth.jwks_algorithms)
    env["EINHERI_MCP_SERVER_JWKS_CACHE_TTL_SECONDS"] = str(auth.jwks_cache_ttl_seconds)
    env["EINHERI_MCP_SERVER_JWKS_TIMEOUT_SECONDS"] = str(auth.jwks_timeout_seconds)
    env["EINHERI_MCP_SERVER_ALLOWED_ORIGINS"] = ",".join(auth.allowed_origins)
    env["EINHERI_MCP_SERVER_ALLOWED_HOSTS"] = ",".join(auth.allowed_hosts)
    env["EINHERI_MCP_SERVER_MAX_BODY_BYTES"] = str(auth.max_request_body_bytes)
    env["EINHERI_MCP_SERVER_MAX_CONCURRENT_TOOL_CALLS"] = str(auth.max_concurrent_tool_calls)
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "einheri.cli.main",
            "mcp-server",
            "serve-http",
            "--workspace",
            workspace.name,
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
        ],
        cwd=_project_root(),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    _wait_http_ready(port, process)
    return process


def _wait_http_ready(port: int, process: subprocess.Popen) -> None:
    deadline = time.time() + 10
    while time.time() < deadline:
        if process.poll() is not None:
            stderr = process.stderr.read() if process.stderr else ""
            raise AssertionError(f"server exited early: {stderr}")
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                return
        except Exception:
            time.sleep(0.05)
    raise AssertionError("HTTP MCP server did not become ready")


def _stop_process(process: subprocess.Popen) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


class _JwksFixture:
    def __init__(self) -> None:
        self.keys: list[dict[str, Any]] = []
        self.request_count = 0
        self.fail = False
        fixture = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                fixture.request_count += 1
                if fixture.fail:
                    self.send_response(503)
                    self.end_headers()
                    return
                if self.path != "/jwks.json":
                    self.send_response(404)
                    self.end_headers()
                    return
                body = json.dumps({"keys": fixture.keys}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, _format: str, *_args: Any) -> None:
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        port = int(self.server.server_address[1])
        self.url = f"http://127.0.0.1:{port}/jwks.json"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _rsa_key(kid: str):
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public_jwk = json.loads(RSAAlgorithm.to_jwk(private_key.public_key()))
    public_jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    return private_key, public_jwk


def _jwks_token(
    settings: Settings,
    private_key,
    *,
    kid: str,
    issuer: str | None = None,
    audience: str | None = None,
    subject: str = "phase5c-jwks-subject",
    client_id: str = "client-jwks",
    scopes: list[str] | None = None,
    expires_in: int = 300,
    not_before_offset: int | None = None,
    algorithm: str = "RS256",
) -> str:
    auth = settings.mcp_server_auth
    assert auth.issuer_url is not None
    assert auth.resource_url is not None
    now = int(time.time())
    payload: dict[str, Any] = {
        "iss": (issuer or str(auth.issuer_url)).rstrip("/"),
        "aud": (audience or str(auth.resource_url)).rstrip("/"),
        "sub": subject,
        "client_id": client_id,
        "scope": " ".join(scopes if scopes is not None else ["mcp:read"]),
        "iat": now,
        "exp": now + expires_in,
    }
    if not_before_offset is not None:
        payload["nbf"] = now + not_before_offset
    return jwt.encode(payload, private_key, algorithm=algorithm, headers={"kid": kid})


async def _http_call(url: str, token: str, tool_name: str, arguments: dict[str, Any] | None = None):
    headers = {
        "Authorization": f"Bearer {token}",
        "Origin": url.rsplit("/mcp", 1)[0],
    }
    async with (
        create_mcp_http_client(headers=headers) as http_client,
        Client(
            streamable_http_client(url, http_client=http_client),
            read_timeout_seconds=10,
        ) as client,
    ):
        return await client.call_tool(tool_name, arguments or {})


def _json_content(result) -> dict[str, Any]:
    return json.loads(result.content[0].text)


def test_mcp_server_exports_are_deny_by_default_and_persist(tmp_path):
    settings = _settings(tmp_path)
    service = _service(settings)

    states = {state.tool_name: state for state in service.list_states()}
    assert states["workspace.info"].eligible is True
    assert states["workspace.info"].exported is False
    assert states["workspace.patch"].eligible is False
    assert states["workspace.patch"].reason == MCP_EXPORT_RISK_NOT_SUPPORTED

    exported = service.export_tool("workspace.info")
    assert exported.exported is True
    assert McpServerExportRepository(settings.storage.database_path).enabled_tool_names() == [
        "workspace.info"
    ]

    unexported = service.unexport_tool("workspace.info")
    assert unexported.exported is False
    assert McpServerExportRepository(settings.storage.database_path).enabled_tool_names() == []


def test_mcp_server_rejects_mutating_and_mcp_backed_tools(tmp_path):
    settings = _settings(tmp_path)
    service = _service(settings)

    with pytest.raises(McpServerExportError) as mutation:
        service.export_tool("workspace.patch")
    assert mutation.value.code == MCP_EXPORT_RISK_NOT_SUPPORTED

    class EmptyInput(BaseModel):
        pass

    async def handler(_args: EmptyInput, _context):
        return {}

    registry = ToolRegistry()
    registry.register(
        ToolDefinition(
            spec=ToolSpec(
                name="mcp.demo.add",
                description="MCP-backed add",
                input_schema=EmptyInput.model_json_schema(),
                risk=ToolRisk.READ_ONLY,
                workspace_required=False,
                backend="mcp",
                origin="mcp:demo",
            ),
            input_model=EmptyInput,
            handler=handler,
        )
    )
    service = McpServerExportService(
        McpServerExportRepository(settings.storage.database_path),
        registry,
    )
    with pytest.raises(McpServerExportError) as backend:
        service.export_tool("mcp.demo.add")
    assert backend.value.code == MCP_EXPORT_BACKEND_NOT_SUPPORTED


def test_mcp_server_cli_exports_without_starting_server(monkeypatch, tmp_path):
    settings = _settings(tmp_path)
    monkeypatch.setattr(cli_main, "load_settings", lambda: settings)
    runner = CliRunner()

    listed = runner.invoke(cli_main.app, ["mcp-server", "exports"])
    exported = runner.invoke(cli_main.app, ["mcp-server", "export", "workspace.info"])
    blocked = runner.invoke(cli_main.app, ["mcp-server", "export", "workspace.patch"])

    assert listed.exit_code == 0
    assert "TOOL\tRISK\tBACKEND\tEXPORTED\tELIGIBLE" in listed.output
    assert exported.exit_code == 0
    assert "exported: workspace.info" in exported.output
    assert blocked.exit_code == 2
    assert MCP_EXPORT_RISK_NOT_SUPPORTED in blocked.output


def test_mcp_server_doctor_reports_jwks_verifier_without_fetching_keys(monkeypatch, tmp_path):
    settings = Settings(
        storage={"database_path": tmp_path / "ai.db"},
        mcp_server_auth={
            "enabled": True,
            "verifier_mode": "jwks",
            "issuer_url": "https://auth.example.invalid",
            "resource_url": "https://mcp.example.invalid/mcp",
            "jwks_url": "https://auth.example.invalid/.well-known/jwks.json",
            "jwks_algorithms": ["RS256"],
            "jwks_cache_ttl_seconds": 123,
            "jwks_timeout_seconds": 4,
        },
    )
    workspace = _workspace(settings, tmp_path / "workspace")
    monkeypatch.setattr(cli_main, "load_settings", lambda: settings)
    runner = CliRunner()

    result = runner.invoke(
        cli_main.app,
        [
            "mcp-server",
            "doctor",
            "--transport",
            "http",
            "--workspace",
            workspace.name,
            "--json",
        ],
    )

    assert result.exit_code == 0
    payload = json.loads(result.output)
    http = payload["checks"]["http"]
    assert http["auth_enabled"] is True
    assert http["verifier"] == "jwks"
    assert http["jwks_endpoint"] == "https://auth.example.invalid"
    assert http["jwks_algorithms"] == ["RS256"]
    assert http["jwks_cache_ttl_seconds"] == 123
    assert http["jwks_timeout_seconds"] == 4.0


@pytest.mark.asyncio
async def test_mcp_server_stdio_lists_and_calls_exported_tool(tmp_path):
    settings = _settings(tmp_path)
    workspace = _git_workspace(settings, tmp_path / "workspace")
    _service(settings).export_tool("workspace.info")

    params = StdioServerParameters(
        command=_python_command(),
        args=[
            "-m",
            "einheri.cli.main",
            "mcp-server",
            "serve",
            "--workspace",
            workspace.name,
        ],
        env=_stdio_env(settings),
        cwd="/tmp",
    )
    async with Client(stdio_client(params), read_timeout_seconds=10) as client:
        tools = await client.list_tools()
        names = {tool.name for tool in tools.tools}
        assert names == {"workspace.info"}

        result = await client.call_tool("workspace.info", {})
        payload = _json_content(result)

    assert result.is_error is False
    assert payload["status"] == "succeeded"
    assert payload["content"]["workspace"]["canonical_root"] == workspace.canonical_root


@pytest.mark.asyncio
async def test_mcp_server_workspace_read_stays_inside_bound_workspace(tmp_path):
    settings = _settings(tmp_path)
    workspace_root = tmp_path / "workspace"
    workspace = _workspace(settings, workspace_root)
    (workspace_root / "inside.txt").write_text("inside", encoding="utf-8")
    (tmp_path / "outside.txt").write_text("outside", encoding="utf-8")
    _service(settings).export_tool("workspace.read")

    params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "einheri.cli.main",
            "mcp-server",
            "serve",
            "--workspace",
            workspace.workspace_id,
        ],
        env=_stdio_env(settings),
        cwd=tmp_path,
    )
    async with Client(stdio_client(params), read_timeout_seconds=10) as client:
        inside = await client.call_tool("workspace.read", {"path": "inside.txt"})
        outside = await client.call_tool("workspace.read", {"path": "../outside.txt"})

    inside_payload = _json_content(inside)
    outside_payload = _json_content(outside)
    assert inside.is_error is False
    assert inside_payload["content"]["content"] == "inside"
    assert outside.is_error is True
    assert outside_payload["status"] == "failed"
    assert "outside" not in outside.content[0].text


def test_mcp_server_http_remote_bind_guard(tmp_path, monkeypatch):
    settings = _settings(tmp_path)
    with pytest.raises(McpServerHttpConfigError) as no_auth:
        validate_http_bind(settings, "0.0.0.0", allow_remote=False)
    assert str(no_auth.value) == "MCP_SERVER_REMOTE_BIND_REQUIRES_AUTH"

    port = 8765
    auth_settings = _http_settings(tmp_path, port)
    monkeypatch.setenv("MCP_TEST_SECRET", "secret")
    with pytest.raises(McpServerHttpConfigError) as no_ack:
        validate_http_bind(auth_settings, "0.0.0.0", allow_remote=False)
    assert str(no_ack.value) == "MCP_SERVER_REMOTE_BIND_REQUIRES_ALLOW_REMOTE"

    with pytest.raises(McpServerHttpConfigError) as dev_remote:
        validate_http_bind(auth_settings, "0.0.0.0", allow_remote=True)
    assert str(dev_remote.value) == "MCP_REMOTE_VERIFIER_NOT_PRODUCTION"

    jwks_settings = Settings(
        storage={"database_path": tmp_path / "jwks.db"},
        mcp_server_auth={
            "enabled": True,
            "verifier_mode": "jwks",
            "issuer_url": "https://auth.example.invalid",
            "resource_url": "https://mcp.example.invalid/mcp",
            "jwks_url": "https://auth.example.invalid/jwks.json",
        },
    )
    validate_http_bind(jwks_settings, "0.0.0.0", allow_remote=True)
    validate_http_bind(settings, "127.0.0.1", allow_remote=False)


def test_mcp_server_jwks_url_policy(tmp_path):
    base = {
        "enabled": True,
        "verifier_mode": "jwks",
        "issuer_url": "https://auth.example.invalid",
        "resource_url": "https://mcp.example.invalid/mcp",
    }
    Settings(
        storage={"database_path": tmp_path / "https.db"},
        mcp_server_auth={**base, "jwks_url": "https://auth.example.invalid/jwks.json"},
    )
    Settings(
        storage={"database_path": tmp_path / "loopback.db"},
        mcp_server_auth={**base, "jwks_url": "http://127.0.0.1:8765/jwks.json"},
    )
    for url in (
        "http://192.168.1.10/jwks.json",
        "file:///tmp/jwks.json",
        "ftp://auth.example.invalid/jwks.json",
        "data:application/json,{}",
        "/tmp/jwks.json",
    ):
        with pytest.raises(ValueError):
            Settings(
                storage={
                    "database_path": tmp_path / f"{hashlib.sha256(url.encode()).hexdigest()}.db"
                },
                mcp_server_auth={**base, "jwks_url": url},
            )


@pytest.mark.asyncio
async def test_mcp_server_streamable_http_auth_and_tool_calls(tmp_path):
    port = _free_port()
    secret = "phase5b-secret"
    settings = _http_settings(tmp_path, port)
    workspace = _git_workspace(settings, tmp_path / "workspace")
    service = _service(settings)
    service.export_tool("system.capabilities")
    service.export_tool("workspace.info")
    service.export_tool("git.status")
    _grant_test_client(settings, "system.capabilities", "workspace.info", "git.status")
    process = _start_http_server(settings, workspace, port, secret)
    url = f"http://127.0.0.1:{port}/mcp"
    try:
        async with create_mcp_http_client() as http_client:
            metadata = await http_client.get(
                f"http://127.0.0.1:{port}/.well-known/oauth-protected-resource/mcp",
                headers={"Host": f"127.0.0.1:{port}"},
            )
        assert metadata.status_code == 200
        body = metadata.json()
        assert body["resource"] == url
        assert body["authorization_servers"] == ["http://auth.test.local/"]
        assert body["scopes_supported"] == ["mcp:read"]

        async with create_mcp_http_client() as http_client:
            missing = await http_client.post(
                url,
                headers={
                    "Origin": f"http://127.0.0.1:{port}",
                    "Content-Type": "application/json",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
        assert missing.status_code == 401
        assert "www-authenticate" in missing.headers

        valid = _token(settings, secret)
        headers = {
            "Authorization": f"Bearer {valid}",
            "Origin": f"http://127.0.0.1:{port}",
        }
        async with (
            create_mcp_http_client(headers=headers) as http_client,
            Client(
                streamable_http_client(url, http_client=http_client),
                read_timeout_seconds=10,
            ) as client,
        ):
            tools = await client.list_tools()
            names = {tool.name for tool in tools.tools}
            assert names == {"git.status", "system.capabilities", "workspace.info"}
            assert "workspace.patch" not in names
            assert not any(name.startswith("mcp.") for name in names)
            workspace_info = await client.call_tool("workspace.info", {})
            git_status = await client.call_tool("git.status", {})
            capabilities = await client.call_tool("system.capabilities", {})

        assert workspace_info.is_error is False
        assert git_status.is_error is False
        assert capabilities.is_error is False
        assert _json_content(workspace_info)["content"]["workspace"]["canonical_root"] == (
            workspace.canonical_root
        )
    finally:
        _stop_process(process)


@pytest.mark.asyncio
async def test_mcp_server_streamable_http_auth_failures_and_origin(tmp_path):
    port = _free_port()
    secret = "phase5b-secret"
    settings = _http_settings(tmp_path, port)
    workspace = _git_workspace(settings, tmp_path / "workspace")
    _service(settings).export_tool("workspace.info")
    process = _start_http_server(settings, workspace, port, secret)
    url = f"http://127.0.0.1:{port}/mcp"
    try:
        async with create_mcp_http_client() as http_client:
            invalid = await http_client.post(
                url,
                headers={
                    "Authorization": "Bearer invalid-token",
                    "Origin": f"http://127.0.0.1:{port}",
                    "Content-Type": "application/json",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            expired = await http_client.post(
                url,
                headers={
                    "Authorization": f"Bearer {_token(settings, secret, expires_in=-1)}",
                    "Origin": f"http://127.0.0.1:{port}",
                    "Content-Type": "application/json",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            wrong_audience = await http_client.post(
                url,
                headers={
                    "Authorization": (
                        f"Bearer {_token(settings, secret, audience='http://other.test/mcp')}"
                    ),
                    "Origin": f"http://127.0.0.1:{port}",
                    "Content-Type": "application/json",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            missing_scope = await http_client.post(
                url,
                headers={
                    "Authorization": f"Bearer {_token(settings, secret, scopes=['other'])}",
                    "Origin": f"http://127.0.0.1:{port}",
                    "Content-Type": "application/json",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            bad_origin = await http_client.post(
                url,
                headers={
                    "Authorization": f"Bearer {_token(settings, secret)}",
                    "Origin": "http://evil.example",
                    "Content-Type": "application/json",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
            bad_host = await http_client.post(
                url,
                headers={
                    "Authorization": f"Bearer {_token(settings, secret)}",
                    "Origin": f"http://127.0.0.1:{port}",
                    "Host": "evil.example",
                    "Content-Type": "application/json",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
        assert invalid.status_code == 401
        assert expired.status_code == 401
        assert wrong_audience.status_code == 401
        assert missing_scope.status_code == 403
        assert bad_origin.status_code == 403
        assert bad_host.status_code == 421

        rows = ToolExecutionRepository(settings.storage.database_path).recent(10)
        assert not any(row["status"] == "succeeded" for row in rows)
    finally:
        _stop_process(process)


@pytest.mark.asyncio
async def test_mcp_server_jwks_verifier_validates_jwt_security_claims(tmp_path):
    fixture = _JwksFixture()
    try:
        key, jwk = _rsa_key("kid-a")
        fixture.keys = [jwk]
        settings = _jwks_http_settings(tmp_path, _free_port(), jwks_url=fixture.url)
        verifier = build_token_verifier(settings)
        assert verifier is not None

        valid = _jwks_token(settings, key, kid="kid-a")
        access_token = await verifier.verify_token(valid)
        assert access_token is not None
        assert access_token.client_id == "client-jwks"
        assert access_token.scopes == ["mcp:read"]

        other_key, _ = _rsa_key("kid-other")
        cases = [
            _jwks_token(settings, other_key, kid="kid-a"),
            _jwks_token(settings, other_key, kid="kid-unknown"),
            _jwks_token(settings, key, kid="kid-a", issuer="http://other-issuer.test"),
            _jwks_token(settings, key, kid="kid-a", audience="http://other-resource.test/mcp"),
            _jwks_token(settings, key, kid="kid-a", expires_in=-1),
            _jwks_token(settings, key, kid="kid-a", not_before_offset=300),
            "malformed.jwt",
            jwt.encode(
                {
                    "iss": str(settings.mcp_server_auth.issuer_url).rstrip("/"),
                    "aud": str(settings.mcp_server_auth.resource_url).rstrip("/"),
                    "exp": int(time.time()) + 300,
                    "client_id": "client-jwks",
                    "scope": "mcp:read",
                },
                "dev-secret-long-enough-for-hs256-tests",
                algorithm="HS256",
                headers={"kid": "kid-a"},
            ),
        ]
        for token in cases:
            assert await verifier.verify_token(token) is None

        missing_client_id = jwt.encode(
            {
                "iss": str(settings.mcp_server_auth.issuer_url).rstrip("/"),
                "aud": str(settings.mcp_server_auth.resource_url).rstrip("/"),
                "exp": int(time.time()) + 300,
                "scope": "mcp:read",
            },
            key,
            algorithm="RS256",
            headers={"kid": "kid-a"},
        )
        assert await verifier.verify_token(missing_client_id) is None
    finally:
        fixture.close()


@pytest.mark.asyncio
async def test_mcp_server_jwks_verifier_caches_rotates_and_fails_closed_on_outage(tmp_path):
    fixture = _JwksFixture()
    try:
        key_a, jwk_a = _rsa_key("kid-a")
        key_b, jwk_b = _rsa_key("kid-b")
        fixture.keys = [jwk_a]
        settings = _jwks_http_settings(tmp_path, _free_port(), jwks_url=fixture.url)
        verifier = build_token_verifier(settings)
        assert verifier is not None

        token_a = _jwks_token(settings, key_a, kid="kid-a")
        assert await verifier.verify_token(token_a) is not None
        first_count = fixture.request_count
        for _ in range(3):
            assert await verifier.verify_token(token_a) is not None
        assert fixture.request_count == first_count

        fixture.keys = [jwk_b]
        token_b = _jwks_token(settings, key_b, kid="kid-b")
        assert await verifier.verify_token(token_b) is not None
        assert fixture.request_count > first_count

        fixture.fail = True
        assert await verifier.verify_token(token_b) is not None
        key_c, _ = _rsa_key("kid-c")
        token_c = _jwks_token(settings, key_c, kid="kid-c")
        assert await verifier.verify_token(token_c) is None
    finally:
        fixture.close()


@pytest.mark.asyncio
async def test_mcp_server_streamable_http_identity_audit_and_no_token_persistence(tmp_path):
    port = _free_port()
    secret = "phase5b-secret"
    settings = _http_settings(tmp_path, port)
    workspace = _workspace(settings, tmp_path / "workspace")
    _service(settings).export_tool("workspace.info")
    _grant_test_client(settings, "workspace.info")
    process = _start_http_server(settings, workspace, port, secret)
    url = f"http://127.0.0.1:{port}/mcp"
    token = _token(settings, secret)
    try:
        result = await _http_call(url, token, "workspace.info")
        assert result.is_error is False
        rows = ToolExecutionRepository(settings.storage.database_path).recent(1)
        metadata = json.loads(rows[0]["input_metadata_json"])
        assert metadata["caller"] == "mcp_server"
        assert metadata["transport"] == "streamable_http"
        assert metadata["authenticated"] is True
        identity = metadata["client_identity"]
        assert identity["client_id"] == "phase5b-client"
        assert identity["scopes"] == ["mcp:read"]
        dumped = json.dumps(rows)
        assert token not in dumped
        assert "Authorization" not in dumped
        assert "Bearer" not in dumped
        assert "phase5b-subject" not in dumped
    finally:
        _stop_process(process)


@pytest.mark.asyncio
async def test_mcp_server_streamable_http_jwks_authentication_and_phase5c_grants(tmp_path):
    fixture = _JwksFixture()
    process = None
    try:
        key, jwk = _rsa_key("kid-a")
        fixture.keys = [jwk]
        port = _free_port()
        settings = _jwks_http_settings(tmp_path, port, jwks_url=fixture.url)
        workspace = _git_workspace(settings, tmp_path / "workspace")
        service = _service(settings)
        service.export_tool("workspace.info")
        service.export_tool("git.status")
        _grant_test_client(
            settings,
            "workspace.info",
            alias="client-jwks",
            client_id="client-jwks",
        )
        process = _start_http_server(settings, workspace, port)
        url = f"http://127.0.0.1:{port}/mcp"

        valid = _jwks_token(settings, key, kid="kid-a", client_id="client-jwks")
        headers = {
            "Authorization": f"Bearer {valid}",
            "Origin": f"http://127.0.0.1:{port}",
        }
        async with (
            create_mcp_http_client(headers=headers) as http_client,
            Client(
                streamable_http_client(url, http_client=http_client),
                read_timeout_seconds=10,
            ) as client,
        ):
            tools = await client.list_tools()
            names = {tool.name for tool in tools.tools}
            assert names == {"workspace.info"}
            assert "workspace.patch" not in names
            assert not any(name.startswith("mcp.") for name in names)
            workspace_info = await client.call_tool("workspace.info", {})
            denied_git = await client.call_tool("git.status", {})

        assert workspace_info.is_error is False
        assert denied_git.is_error is True

        unknown = _jwks_token(settings, key, kid="kid-a", client_id="unknown-jwks")
        unknown_headers = {
            "Authorization": f"Bearer {unknown}",
            "Origin": f"http://127.0.0.1:{port}",
        }
        async with (
            create_mcp_http_client(headers=unknown_headers) as http_client,
            Client(
                streamable_http_client(url, http_client=http_client),
                read_timeout_seconds=10,
            ) as client,
        ):
            tools = await client.list_tools()
            assert tools.tools == []

        missing_scope = _jwks_token(settings, key, kid="kid-a", scopes=["other"])
        async with create_mcp_http_client() as http_client:
            response = await http_client.post(
                url,
                headers={
                    "Authorization": f"Bearer {missing_scope}",
                    "Origin": f"http://127.0.0.1:{port}",
                    "Content-Type": "application/json",
                },
                json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
            )
        assert response.status_code == 403

        rows = ToolExecutionRepository(settings.storage.database_path).recent(10)
        dumped = json.dumps(rows)
        assert valid not in dumped
        assert unknown not in dumped
        assert "Authorization" not in dumped
        assert "Bearer" not in dumped
        assert "phase5c-jwks-subject" not in dumped
        assert "PRIVATE KEY" not in dumped
    finally:
        if process is not None:
            _stop_process(process)
        fixture.close()


@pytest.mark.asyncio
async def test_mcp_server_streamable_http_request_bound_and_concurrency(tmp_path):
    port = _free_port()
    secret = "phase5b-secret"
    settings = _http_settings(tmp_path, port)
    workspace = _workspace(settings, tmp_path / "workspace")
    _service(settings).export_tool("workspace.info")
    _grant_test_client(settings, "workspace.info")
    process = _start_http_server(settings, workspace, port, secret)
    url = f"http://127.0.0.1:{port}/mcp"
    token = _token(settings, secret)
    try:
        async with create_mcp_http_client() as http_client:
            oversized = await http_client.post(
                url,
                headers={
                    "Authorization": f"Bearer {token}",
                    "Origin": f"http://127.0.0.1:{port}",
                    "Content-Type": "application/json",
                },
                content=b"{" + (b'"x":' + b'"' + b"a" * 5000 + b'"') + b"}",
            )
        assert oversized.status_code == 413

        results = await asyncio.gather(
            *[_http_call(url, token, "workspace.info") for _ in range(4)]
        )
        assert all(result.is_error is False for result in results)
        roots = {
            _json_content(result)["content"]["workspace"]["canonical_root"] for result in results
        }
        assert roots == {workspace.canonical_root}
    finally:
        _stop_process(process)


@pytest.mark.asyncio
async def test_mcp_server_stdio_and_http_parity(tmp_path):
    port = _free_port()
    secret = "phase5b-secret"
    settings = _http_settings(tmp_path, port)
    workspace = _git_workspace(settings, tmp_path / "workspace")
    service = _service(settings)
    service.export_tool("workspace.info")
    service.export_tool("git.status")
    _grant_test_client(settings, "workspace.info", "git.status")
    http_process = _start_http_server(settings, workspace, port, secret)
    stdio_params = StdioServerParameters(
        command=sys.executable,
        args=[
            "-m",
            "einheri.cli.main",
            "mcp-server",
            "serve",
            "--workspace",
            workspace.name,
        ],
        env=_stdio_env(settings),
        cwd="/tmp",
    )
    url = f"http://127.0.0.1:{port}/mcp"
    token = _token(settings, secret)
    try:
        async with Client(stdio_client(stdio_params), read_timeout_seconds=10) as stdio:
            stdio_workspace = await stdio.call_tool("workspace.info", {})
            stdio_git = await stdio.call_tool("git.status", {})
        http_workspace = await _http_call(url, token, "workspace.info")
        http_git = await _http_call(url, token, "git.status")

        assert _json_content(stdio_workspace)["content"] == _json_content(http_workspace)["content"]
        assert (
            _json_content(stdio_git)["content"]["branch"]
            == _json_content(http_git)["content"]["branch"]
        )
    finally:
        _stop_process(http_process)


@pytest.mark.asyncio
async def test_mcp_server_valid_unknown_http_client_gets_zero_tools(tmp_path):
    port = _free_port()
    secret = "phase5c-secret"
    settings = _http_settings(tmp_path, port)
    workspace = _workspace(settings, tmp_path / "workspace")
    _service(settings).export_tool("workspace.info")
    process = _start_http_server(settings, workspace, port, secret)
    url = f"http://127.0.0.1:{port}/mcp"
    token = _token(settings, secret, client_id="unknown-client")
    try:
        headers = {
            "Authorization": f"Bearer {token}",
            "Origin": f"http://127.0.0.1:{port}",
        }
        async with (
            create_mcp_http_client(headers=headers) as http_client,
            Client(
                streamable_http_client(url, http_client=http_client),
                read_timeout_seconds=10,
            ) as client,
        ):
            tools = await client.list_tools()
            result = await client.call_tool("workspace.info", {})
        assert tools.tools == []
        assert result.is_error is True
        assert _json_content(result)["error_code"] == "MCP_CLIENT_TOOL_NOT_GRANTED"
    finally:
        _stop_process(process)


@pytest.mark.asyncio
async def test_mcp_server_multi_client_isolation_and_cache_safety(tmp_path):
    port = _free_port()
    secret = "phase5c-secret"
    settings = _http_settings(tmp_path, port)
    workspace = _git_workspace(settings, tmp_path / "workspace")
    export_service = _service(settings)
    export_service.export_tool("workspace.info")
    export_service.export_tool("git.status")
    authz = _authz_service(settings)
    issuer = str(settings.mcp_server_auth.issuer_url)
    authz.create_client(alias="client-a", issuer=issuer, client_id="client-a")
    authz.create_client(alias="client-b", issuer=issuer, client_id="client-b")
    authz.grant_tool("client-a", "workspace.info")
    authz.grant_tool("client-b", "git.status")
    process = _start_http_server(settings, workspace, port, secret)
    url = f"http://127.0.0.1:{port}/mcp"
    token_a = _token(settings, secret, client_id="client-a")
    token_b = _token(settings, secret, client_id="client-b")

    async def list_and_call(token: str, allowed: str, denied: str):
        headers = {
            "Authorization": f"Bearer {token}",
            "Origin": f"http://127.0.0.1:{port}",
        }
        async with (
            create_mcp_http_client(headers=headers) as http_client,
            Client(
                streamable_http_client(url, http_client=http_client),
                read_timeout_seconds=10,
            ) as client,
        ):
            tools = await client.list_tools(cache_mode="reload")
            ok = await client.call_tool(allowed, {})
            no = await client.call_tool(denied, {})
        return {tool.name for tool in tools.tools}, ok, no

    try:
        a_tools, a_ok, a_no = await list_and_call(token_a, "workspace.info", "git.status")
        b_tools, b_ok, b_no = await list_and_call(token_b, "git.status", "workspace.info")
        a_tools_again, _a_ok_again, _a_no_again = await list_and_call(
            token_a, "workspace.info", "git.status"
        )
        concurrent = await asyncio.gather(
            list_and_call(token_a, "workspace.info", "git.status"),
            list_and_call(token_b, "git.status", "workspace.info"),
        )
        assert a_tools == {"workspace.info"}
        assert b_tools == {"git.status"}
        assert a_tools_again == {"workspace.info"}
        assert concurrent[0][0] == {"workspace.info"}
        assert concurrent[1][0] == {"git.status"}
        assert a_ok.is_error is False
        assert b_ok.is_error is False
        assert a_no.is_error is True
        assert b_no.is_error is True
    finally:
        _stop_process(process)


@pytest.mark.asyncio
async def test_mcp_server_disable_reenable_revoke_and_global_unexport(tmp_path):
    port = _free_port()
    secret = "phase5c-secret"
    settings = _http_settings(tmp_path, port)
    workspace = _workspace(settings, tmp_path / "workspace")
    export_service = _service(settings)
    export_service.export_tool("workspace.info")
    export_service.export_tool("system.capabilities")
    _grant_test_client(settings, "workspace.info")
    process = _start_http_server(settings, workspace, port, secret)
    url = f"http://127.0.0.1:{port}/mcp"
    token = _token(settings, secret)
    principal_repo = McpServerPrincipalRepository(settings.storage.database_path)
    authz = _authz_service(settings)
    try:
        assert (await _http_call(url, token, "workspace.info")).is_error is False
        principal_repo.set_enabled("phase5b-client", False)
        assert (await _http_call(url, token, "workspace.info")).is_error is True
        principal_repo.set_enabled("phase5b-client", True)
        assert (await _http_call(url, token, "workspace.info")).is_error is False
        authz.revoke_tool("phase5b-client", "workspace.info")
        assert (await _http_call(url, token, "workspace.info")).is_error is True
        authz.grant_tool("phase5b-client", "workspace.info")
        export_service.unexport_tool("workspace.info")
        assert (await _http_call(url, token, "workspace.info")).is_error is True
        states = {state.tool_name: state for state in authz.list_grants("phase5b-client")}
        assert states["workspace.info"].state == "NOT_EXPORTED"
        export_service.export_tool("system.capabilities")
        headers = {
            "Authorization": f"Bearer {token}",
            "Origin": f"http://127.0.0.1:{port}",
        }
        async with (
            create_mcp_http_client(headers=headers) as http_client,
            Client(
                streamable_http_client(url, http_client=http_client),
                read_timeout_seconds=10,
            ) as client,
        ):
            tools = await client.list_tools(cache_mode="reload")
        assert "system.capabilities" not in {tool.name for tool in tools.tools}
    finally:
        _stop_process(process)


def test_mcp_server_subject_specific_policy_hashes_subject(tmp_path):
    settings = _http_settings(tmp_path, 8765)
    _service(settings).export_tool("workspace.info")
    authz = _authz_service(settings)
    issuer = str(settings.mcp_server_auth.issuer_url)
    subject_hash = hashlib.sha256(b"subject-a").hexdigest()
    authz.create_client(
        alias="subject-a",
        issuer=issuer,
        client_id="desktop",
        match_mode="SUBJECT",
        subject_hash=subject_hash,
    )
    authz.grant_tool("subject-a", "workspace.info")
    identity_a = type(
        "Identity",
        (),
        {
            "issuer": issuer,
            "client_id": "desktop",
            "subject_hash": subject_hash,
            "audit_metadata": lambda self: {},
        },
    )()
    identity_b = type(
        "Identity",
        (),
        {
            "issuer": issuer,
            "client_id": "desktop",
            "subject_hash": hashlib.sha256(b"subject-b").hexdigest(),
            "audit_metadata": lambda self: {},
        },
    )()
    assert [definition.spec.name for definition in authz.effective_definitions(identity_a)] == [
        "workspace.info"
    ]
    assert authz.effective_definitions(identity_b) == []
    records = McpServerPrincipalRepository(settings.storage.database_path).list()
    assert records[0].subject_hash == subject_hash
    assert records[0].subject_hash != "subject-a"


def test_mcp_server_grant_schema_hash_pinning_blocks_drift(tmp_path):
    settings = _settings(tmp_path)

    class InputA(BaseModel):
        path: str

    class InputB(BaseModel):
        path: str
        limit: int

    async def handler(_args, _context):
        return {"ok": True}

    def registry(input_model):
        item = ToolRegistry()
        item.register(
            ToolDefinition(
                spec=ToolSpec(
                    name="test.read",
                    description="test read",
                    input_schema=input_model.model_json_schema(),
                    risk=ToolRisk.READ_ONLY,
                    workspace_required=False,
                ),
                input_model=input_model,
                handler=handler,
            )
        )
        return item

    principal_repo = McpServerPrincipalRepository(settings.storage.database_path)
    grant_repo = McpServerGrantRepository(settings.storage.database_path)
    export_repo = McpServerExportRepository(settings.storage.database_path)
    export_repo.set_enabled("test.read", True)
    service_a = McpClientAuthorizationService(
        principal_repo,
        grant_repo,
        export_repo,
        ToolExecutionRepository(settings.storage.database_path),
        registry(InputA),
    )
    service_a.create_client(alias="client", issuer="issuer", client_id="client")
    service_a.grant_tool("client", "test.read")
    assert service_a.list_grants("client")[0].state == "ACTIVE"

    service_b = McpClientAuthorizationService(
        principal_repo,
        grant_repo,
        export_repo,
        ToolExecutionRepository(settings.storage.database_path),
        registry(InputB),
    )
    assert service_b.list_grants("client")[0].state == "SCHEMA_CHANGED"
    service_b.grant_tool("client", "test.read")
    assert service_b.list_grants("client")[0].state == "ACTIVE"


def test_mcp_server_default_origins_name_the_exact_port():
    for host in ("127.0.0.1", "localhost", "::1"):
        assert _default_allowed_origins(host, 8765) == [
            "http://127.0.0.1:8765",
            "http://localhost:8765",
            "http://[::1]:8765",
        ]
    assert not any("*" in origin for origin in _default_allowed_origins("127.0.0.1", 8765))
    assert _default_allowed_origins("mcp.example", 9443) == ["https://mcp.example:9443"]

"""The request boundary applies to every native API router.

Each router gets a probe: a request that succeeds from a loopback client without an
Origin header. Every probe is then replayed with a foreign Host, an unlisted Origin and
a text/plain body, all of which must be rejected before the route runs.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest

from einheri.config import Settings, load_settings
from einheri.main import create_test_app
from einheri.storage.knowledge import KnowledgeRepository
from einheri.storage.workspace import WorkspaceRepository
from tests.fixtures.fakes import FakeProvider

CHAT_BODY = {"messages": [{"role": "user", "content": "hello"}]}
OPENAI_BODY = {"model": "local-fast", "messages": [{"role": "user", "content": "hello"}]}


@dataclass(frozen=True)
class Probe:
    router: str
    method: str
    path: str
    body: Callable[[Path, int], dict[str, Any] | None]
    # A POST that the text/plain check is exercised against for this router.
    post_path: str
    post_body: Callable[[Path, int], dict[str, Any]]


def _none(_root: Path, _n: int) -> None:
    return None


def _collection(_root: Path, n: int) -> dict[str, Any]:
    return {"name": f"probe-{n}"}


def _workspace(root: Path, n: int) -> dict[str, Any]:
    path = root / f"ws-{n}"
    path.mkdir(exist_ok=True)
    return {"name": f"ws-{n}", "path": str(path)}


def _chat(_root: Path, _n: int) -> dict[str, Any]:
    return CHAT_BODY


def _openai(_root: Path, _n: int) -> dict[str, Any]:
    return OPENAI_BODY


PROBES = [
    Probe("health", "GET", "/health", _none, "/health", _chat),
    Probe("ready", "GET", "/ready", _none, "/ready", _chat),
    Probe("metrics", "GET", "/metrics", _none, "/metrics", _chat),
    Probe("internal", "GET", "/internal/ai/healthz", _none, "/internal/ai/healthz", _chat),
    Probe("models", "GET", "/v1/models", _none, "/v1/route", lambda r, n: {"prompt": "x"}),
    Probe("chat", "POST", "/v1/chat", _chat, "/v1/chat", _chat),
    Probe("chat_stream", "POST", "/v1/chat/stream", _chat, "/v1/chat/stream", _chat),
    Probe(
        "openai",
        "POST",
        "/v1/chat/completions",
        _openai,
        "/v1/chat/completions",
        _openai,
    ),
    Probe(
        "knowledge",
        "POST",
        "/v1/knowledge/collections",
        _collection,
        "/v1/knowledge/collections",
        _collection,
    ),
    Probe("workspaces", "POST", "/v1/workspaces", _workspace, "/v1/workspaces", _workspace),
    Probe("tools", "GET", "/v1/tools", _none, "/v1/tools", _chat),
]


class Harness:
    def __init__(self, tmp_path: Path, settings: Settings) -> None:
        self.root = tmp_path / "roots"
        self.root.mkdir()
        self.settings = settings
        self.provider = FakeProvider()
        self.app = create_test_app(settings, self.provider)
        self._n = 0

    def client(self) -> httpx.AsyncClient:
        # No default Host: each request names its own.
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=self.app), base_url="http://127.0.0.1"
        )

    async def send(
        self,
        client: httpx.AsyncClient,
        probe: Probe,
        headers: dict[str, str],
    ) -> httpx.Response:
        self._n += 1
        body = probe.body(self.root, self._n)
        if body is None:
            return await client.request(probe.method, probe.path, headers=headers)
        return await client.request(probe.method, probe.path, json=body, headers=headers)

    async def send_text_plain(
        self, client: httpx.AsyncClient, probe: Probe, headers: dict[str, str]
    ) -> httpx.Response:
        self._n += 1
        payload = json.dumps(probe.post_body(self.root, self._n)).encode()
        return await client.post(
            probe.post_path,
            content=payload,
            headers={**headers, "content-type": "text/plain"},
        )

    def state_changes(self) -> tuple[int, int, int]:
        db = self.settings.storage.database_path
        collections = len(KnowledgeRepository(db).list_collections()) if db.exists() else 0
        workspaces = len(WorkspaceRepository(db).list_workspaces()) if db.exists() else 0
        return collections, workspaces, len(self.provider.requests)


def _assert_rejected(response: httpx.Response, check: str) -> None:
    assert response.status_code == 403, response.text
    error = response.json()["error"]
    assert error["code"] == "REQUEST_BOUNDARY_REJECTED"
    assert error["details"] == {"check": check}
    assert error["request_id"]


def _assert_ok(response: httpx.Response) -> None:
    assert response.status_code == 200, response.text


@pytest.fixture
def harness(tmp_path: Path, settings: Settings) -> Harness:
    return Harness(tmp_path, settings)


@pytest.mark.asyncio
@pytest.mark.parametrize("probe", PROBES, ids=lambda probe: probe.router)
async def test_foreign_host_is_rejected(harness: Harness, probe: Probe):
    before = harness.state_changes()
    async with harness.client() as client:
        for host in ("foreign.example", "foreign.example:8090", "127.0.0.1.foreign.example"):
            _assert_rejected(await harness.send(client, probe, {"host": host}), "host")
    assert harness.state_changes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("probe", PROBES, ids=lambda probe: probe.router)
async def test_unlisted_origin_is_rejected(harness: Harness, probe: Probe):
    before = harness.state_changes()
    async with harness.client() as client:
        for origin in (
            "https://foreign.example",
            "http://127.0.0.1:8090",  # loopback origins are not implicitly trusted
            "null",
            "",
        ):
            response = await harness.send(
                client, probe, {"host": "127.0.0.1:8090", "origin": origin}
            )
            _assert_rejected(response, "origin")
    assert harness.state_changes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("probe", PROBES, ids=lambda probe: probe.router)
async def test_text_plain_post_is_rejected(harness: Harness, probe: Probe):
    before = harness.state_changes()
    async with harness.client() as client:
        response = await harness.send_text_plain(client, probe, {"host": "127.0.0.1:8090"})
    _assert_rejected(response, "content_type")
    assert harness.state_changes() == before


@pytest.mark.asyncio
@pytest.mark.parametrize("probe", PROBES, ids=lambda probe: probe.router)
async def test_loopback_hosts_without_origin_work(harness: Harness, probe: Probe):
    async with harness.client() as client:
        for host in ("127.0.0.1", "localhost", "localhost:1234", "[::1]", "[::1]:8090", "::1"):
            _assert_ok(await harness.send(client, probe, {"host": host}))


@pytest.mark.asyncio
@pytest.mark.parametrize("probe", PROBES, ids=lambda probe: probe.router)
async def test_published_container_port_host_works(harness: Harness, probe: Probe):
    async with harness.client() as client:
        _assert_ok(await harness.send(client, probe, {"host": "127.0.0.1:8090"}))


@pytest.mark.asyncio
@pytest.mark.parametrize("probe", PROBES, ids=lambda probe: probe.router)
async def test_allowlisted_host_and_origin_work(harness: Harness, probe: Probe):
    harness.settings.api.allowed_hosts = [
        "host.containers.internal",
        "einheri.internal:8443",
        "proxy.example:*",
    ]
    harness.settings.api.allowed_origins = ["https://ui.example/"]
    async with harness.client() as client:
        for host in (
            "host.containers.internal:8090",
            "HOST.CONTAINERS.INTERNAL",
            "einheri.internal:8443",
            "proxy.example:9443",
        ):
            _assert_ok(await harness.send(client, probe, {"host": host}))
        _assert_ok(
            await harness.send(
                client, probe, {"host": "127.0.0.1:8090", "origin": "https://ui.example"}
            )
        )
        _assert_ok(
            await harness.send(
                client,
                probe,
                {"host": "einheri.internal:8443", "origin": "https://ui.example"},
            )
        )
        # An allowlisted host with a pinned port does not open other ports.
        _assert_rejected(
            await harness.send(client, probe, {"host": "einheri.internal:9999"}), "host"
        )
        # An allowlisted Origin does not bypass the Host check.
        _assert_rejected(
            await harness.send(
                client, probe, {"host": "foreign.example", "origin": "https://ui.example"}
            ),
            "host",
        )


@pytest.mark.asyncio
async def test_json_content_type_variants_and_bodyless_posts(harness: Harness):
    workspace = harness.root / "repo"
    workspace.mkdir()
    async with harness.client() as client:
        headers = {"host": "127.0.0.1:8090"}
        charset = await client.post(
            "/v1/chat",
            content=json.dumps(CHAT_BODY).encode(),
            headers={**headers, "content-type": "application/json; charset=utf-8"},
        )
        vendor = await client.post(
            "/v1/chat",
            content=json.dumps(CHAT_BODY).encode(),
            headers={**headers, "content-type": "application/vnd.einheri+json"},
        )
        missing = await client.post(
            "/v1/chat", content=json.dumps(CHAT_BODY).encode(), headers=headers
        )
        form = await client.post("/v1/chat", data={"messages": "x"}, headers=headers)
        created = await client.post(
            "/v1/workspaces", json={"name": "repo", "path": str(workspace)}, headers=headers
        )
        # A POST without a body (CLI and SDK index calls) needs no content type.
        indexed = await client.post("/v1/workspaces/repo/index", headers=headers)
        deleted = await client.delete("/v1/workspaces/repo", headers=headers)

    _assert_ok(charset)
    _assert_ok(vendor)
    _assert_rejected(missing, "content_type")
    _assert_rejected(form, "content_type")
    _assert_ok(created)
    _assert_ok(indexed)
    _assert_ok(deleted)


@pytest.mark.asyncio
async def test_put_and_patch_bodies_are_checked_before_routing(harness: Harness):
    async with harness.client() as client:
        headers = {"host": "127.0.0.1:8090", "content-type": "text/plain"}
        put = await client.put("/v1/workspaces/repo", content=b"{}", headers=headers)
        patch = await client.patch("/v1/workspaces/repo", content=b"{}", headers=headers)
    _assert_rejected(put, "content_type")
    _assert_rejected(patch, "content_type")


@pytest.mark.asyncio
async def test_unknown_paths_and_openapi_are_covered(harness: Harness):
    async with harness.client() as client:
        foreign = {"host": "foreign.example"}
        docs = await client.get("/docs", headers=foreign)
        schema = await client.get("/openapi.json", headers=foreign)
        missing = await client.get("/nope", headers=foreign)
        local_schema = await client.get("/openapi.json", headers={"host": "127.0.0.1:8090"})
    for response in (docs, schema, missing):
        _assert_rejected(response, "host")
    _assert_ok(local_schema)


@pytest.mark.asyncio
async def test_missing_host_is_rejected(harness: Harness):
    scope_app = harness.app
    messages: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        messages.append(message)

    await scope_app(
        {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.0",
            "method": "GET",
            "scheme": "http",
            "path": "/health",
            "raw_path": b"/health",
            "query_string": b"",
            "root_path": "",
            "headers": [],
            "client": ("127.0.0.1", 12345),
            "server": ("127.0.0.1", 8090),
        },
        receive,
        send,
    )
    assert messages[0]["status"] == 403


def test_env_settings_are_parsed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("EINHERI_DATABASE_PATH", str(tmp_path / "ai.db"))
    monkeypatch.setenv(
        "EINHERI_API_ALLOWED_HOSTS", " host.containers.internal , einheri.internal:8443 ,"
    )
    monkeypatch.setenv("EINHERI_API_ALLOWED_ORIGINS", "https://ui.example")
    settings = load_settings()
    assert settings.api.allowed_hosts == ["host.containers.internal", "einheri.internal:8443"]
    assert settings.api.allowed_origins == ["https://ui.example"]


def test_defaults_allow_only_loopback():
    settings = Settings()
    assert settings.api.allowed_hosts == []
    assert settings.api.allowed_origins == []

from __future__ import annotations

import asyncio

import httpx
import pytest

from einheri.api.schemas import ChatMessage, ChatRequest, Usage
from einheri.client import EinheriAPIError, EinheriClient
from einheri.knowledge.service import KnowledgeService
from einheri.main import create_test_app
from einheri.orchestration.service import OrchestrationService
from einheri.providers.base import ProviderChatResponse, ProviderStreamEvent
from einheri.storage.knowledge import KnowledgeRepository
from einheri.storage.repository import TelemetryRepository
from tests.fixtures.fakes import FakeProvider


@pytest.mark.asyncio
async def test_orchestration_stream_matches_non_stream_content(settings):
    provider = FakeProvider()
    service = OrchestrationService(
        settings,
        provider,
        TelemetryRepository(settings.storage.database_path),
    )
    request = ChatRequest(messages=[ChatMessage(role="user", content="hello")])

    normal = await service.chat(request, request_id="normal")
    events = [event async for event in service.chat_stream(request, request_id="stream")]
    streamed = "".join(str(event.get("delta") or "") for event in events)

    assert streamed == normal.content
    assert events[0]["event"] == "response.started"
    assert events[-1]["event"] == "response.completed"
    final = events[-1]["response"]
    assert isinstance(final, dict)
    assert final["content"] == normal.content
    assert final["timing"]["first_token_ms"] is not None


@pytest.mark.asyncio
async def test_native_stream_sse_and_openai_compat(settings):
    app = create_test_app(settings, FakeProvider())
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8090",
    ) as client:
        native = await client.post(
            "/v1/chat/stream",
            json={"messages": [{"role": "user", "content": "hello"}]},
        )
        openai_plain = await client.post(
            "/v1/chat/completions",
            json={
                "model": "local-fast",
                "messages": [{"role": "user", "content": "hello"}],
            },
        )
        openai_stream = await client.post(
            "/v1/chat/completions",
            json={
                "model": "local-fast",
                "messages": [{"role": "user", "content": "hello"}],
                "stream": True,
            },
        )
        unsupported = await client.post(
            "/v1/chat/completions",
            json={
                "model": "local-fast",
                "messages": [{"role": "user", "content": "hello"}],
                "tools": [],
            },
        )
        invalid_model = await client.post(
            "/v1/chat/completions",
            json={
                "model": "raw-provider-model",
                "messages": [{"role": "user", "content": "hello"}],
            },
        )

    assert native.status_code == 200
    assert "event: response.delta" in native.text
    assert "event: response.completed" in native.text
    assert openai_plain.status_code == 200
    assert openai_plain.json()["object"] == "chat.completion"
    assert openai_plain.json()["choices"][0]["message"]["content"].startswith("answer from")
    assert openai_stream.status_code == 200
    assert "chat.completion.chunk" in openai_stream.text
    assert "data: [DONE]" in openai_stream.text
    assert unsupported.status_code == 400
    assert unsupported.json()["error"]["code"] == "unsupported_field"
    assert invalid_model.status_code == 400
    assert invalid_model.json()["error"]["code"] == "invalid_request"


@pytest.mark.asyncio
async def test_streaming_rejects_stale_knowledge_before_generation(settings, tmp_path):
    provider = FakeProvider()
    knowledge = KnowledgeService(
        settings,
        KnowledgeRepository(settings.storage.database_path),
        provider,
    )
    collection = knowledge.create_collection("docs")
    root = tmp_path / "docs"
    root.mkdir()
    note = root / "note.md"
    note.write_text("alpha token\n", encoding="utf-8")
    await knowledge.index_path("docs", root)
    note.write_text("beta token\n", encoding="utf-8")
    service = OrchestrationService(
        settings,
        provider,
        TelemetryRepository(settings.storage.database_path),
        knowledge_service=knowledge,
    )

    with pytest.raises(Exception) as exc_info:
        _ = [
            event
            async for event in service.chat_stream(
                ChatRequest(
                    messages=[ChatMessage(role="user", content="token")],
                    knowledge={"collections": [collection.collection_id], "mode": "lexical"},
                ),
                request_id="stale",
            )
        ]

    assert "Knowledge retrieval failed" in str(exc_info.value)
    assert provider.requests == []


@pytest.mark.asyncio
async def test_stream_cancellation_releases_model_capacity(settings):
    settings.operations.max_concurrent_model_requests = 1
    settings.operations.model_backpressure_timeout_seconds = 0.01
    provider = SlowStreamingProvider()
    service = OrchestrationService(
        settings,
        provider,
        TelemetryRepository(settings.storage.database_path),
    )
    request = ChatRequest(messages=[ChatMessage(role="user", content="hello")])
    stream = service.chat_stream(request, request_id="cancelled")

    started = await stream.__anext__()
    first_delta = await stream.__anext__()
    assert started["event"] == "response.started"
    assert first_delta == {"event": "response.delta", "delta": "first"}

    with pytest.raises(Exception) as exc_info:
        await service.chat(request, request_id="blocked")
    assert getattr(exc_info.value, "code", None) == "BACKPRESSURE"

    await stream.aclose()
    await asyncio.wait_for(provider.cancelled.wait(), timeout=1)
    assert service.active_model_requests == 0

    recovered = await service.chat(request, request_id="recovered")
    assert recovered.content.startswith("answer from")


class SlowStreamingProvider(FakeProvider):
    def __init__(self) -> None:
        super().__init__()
        self.cancelled = asyncio.Event()

    async def chat_stream(self, request):
        self.requests.append(request)
        try:
            yield ProviderStreamEvent(type="response.started", elapsed_ms=0)
            yield ProviderStreamEvent(type="response.delta", delta="first", elapsed_ms=1)
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            self.cancelled.set()
            raise
        finally:
            self.cancelled.set()
        yield ProviderStreamEvent(
            type="response.completed",
            response=ProviderChatResponse(
                model=request.model,
                content="first",
                finish_reason="stop",
                usage=Usage(prompt_tokens=1, completion_tokens=1, total_tokens=2),
                latency_ms=2,
            ),
            elapsed_ms=2,
        )


def test_python_client_uses_http_shapes_and_maps_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/health":
            return httpx.Response(200, json={"status": "ok"})
        if request.url.path == "/ready":
            return httpx.Response(503, json={"status": "degraded"})
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"models": []})
        if request.url.path == "/v1/chat":
            return httpx.Response(200, json={"content": "hello"})
        if request.url.path == "/v1/chat/stream":
            return httpx.Response(
                200,
                content=(
                    b'event: response.delta\ndata: {"event":"response.delta","delta":"he"}\n\n'
                    b'event: response.delta\ndata: {"event":"response.delta","delta":"llo"}\n\n'
                ),
            )
        return httpx.Response(
            400,
            json={
                "error": {
                    "code": "BAD",
                    "message": "bad request",
                    "request_id": "req-1",
                }
            },
        )

    client = EinheriClient("http://test")
    client._client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://test")

    assert client.health()["status"] == "ok"
    assert client.ready()["status"] == "degraded"
    assert client.models()["models"] == []
    assert client.chat("hello")["content"] == "hello"
    assert "".join(event["delta"] for event in client.chat_stream("hello")) == "hello"
    with pytest.raises(EinheriAPIError) as exc_info:
        client._get("/bad")
    assert exc_info.value.status_code == 400
    assert exc_info.value.code == "BAD"
    assert exc_info.value.request_id == "req-1"

from __future__ import annotations

import asyncio

import httpx
import pytest

from einheri.api.schemas import Usage
from einheri.main import create_test_app
from einheri.providers.base import ProviderChatRequest, ProviderChatResponse, ProviderToolCall
from einheri.storage.knowledge import KnowledgeRepository
from einheri.storage.tools import ToolApprovalRepository, ToolExecutionRepository
from einheri.storage.workspace import WorkspaceRepository
from tests.fixtures.fakes import FakeCloudProvider, FakeProvider


def transport(settings, provider=None) -> httpx.ASGITransport:
    return httpx.ASGITransport(app=create_test_app(settings, provider or FakeProvider()))


class PatchProposalProvider(FakeProvider):
    async def chat(self, request: ProviderChatRequest) -> ProviderChatResponse:
        self.requests.append(request)
        if len(self.requests) == 1:
            tool_names = {
                tool["function"]["name"]
                for tool in request.tools or []
                if tool.get("type") == "function"
            }
            if "workspace.patch" in tool_names:
                return ProviderChatResponse(
                    model=request.model,
                    content="",
                    finish_reason="stop",
                    usage=Usage(prompt_tokens=5, completion_tokens=0, total_tokens=5),
                    latency_ms=2,
                    tool_calls=[
                        ProviderToolCall(
                            tool_call_id="patch-1",
                            name="workspace.patch",
                            arguments={
                                "path": "README.md",
                                "operations": [
                                    {
                                        "expected_text": "alpha\n",
                                        "replacement_text": "beta\n",
                                    }
                                ],
                            },
                        )
                    ],
                )
            return ProviderChatResponse(
                model=request.model,
                content="workspace.patch was not available.",
                finish_reason="stop",
                usage=Usage(prompt_tokens=5, completion_tokens=4, total_tokens=9),
                latency_ms=2,
            )
        return ProviderChatResponse(
            model=request.model,
            content="Mutation was not applied.",
            finish_reason="stop",
            usage=Usage(prompt_tokens=7, completion_tokens=5, total_tokens=12),
            latency_ms=2,
        )


class SlowProvider(FakeProvider):
    async def chat(self, request: ProviderChatRequest) -> ProviderChatResponse:
        self.requests.append(request)
        await asyncio.sleep(0.2)
        return ProviderChatResponse(
            model=request.model,
            content="slow answer",
            finish_reason="stop",
            usage=Usage(prompt_tokens=1, completion_tokens=2, total_tokens=3),
            latency_ms=200,
        )


@pytest.mark.asyncio
async def test_health_does_not_require_ollama(settings):
    async with httpx.AsyncClient(
        transport=transport(settings, FakeProvider(reachable=False)),
        base_url="http://127.0.0.1:8090",
    ) as client:
        response = await client.get("/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


@pytest.mark.asyncio
async def test_metrics_are_bounded_and_privacy_safe(settings):
    async with httpx.AsyncClient(
        transport=transport(settings), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.get("/metrics")
    assert response.status_code == 200
    text = response.text
    assert "einheri_requests_total" in text
    assert "einheri_model_concurrency_limit" in text
    assert "prompt" not in text.lower()
    assert "request_id" not in text


@pytest.mark.asyncio
async def test_model_backpressure_is_structured(settings):
    settings = settings.model_copy(
        update={
            "operations": settings.operations.model_copy(
                update={
                    "max_concurrent_model_requests": 1,
                    "model_backpressure_timeout_seconds": 0.01,
                }
            )
        }
    )
    async with httpx.AsyncClient(
        transport=transport(settings, SlowProvider()),
        base_url="http://127.0.0.1:8090",
    ) as client:
        first = asyncio.create_task(
            client.post("/v1/chat", json={"messages": [{"role": "user", "content": "one"}]})
        )
        await asyncio.sleep(0.05)
        second = await client.post(
            "/v1/chat",
            json={"messages": [{"role": "user", "content": "two"}]},
        )
        first_response = await first
        metrics = await client.get("/metrics")
    assert first_response.status_code == 200
    assert second.status_code == 503
    assert second.json()["error"]["code"] == "BACKPRESSURE"
    assert "einheri_backpressure_rejections_total 1" in metrics.text


@pytest.mark.asyncio
async def test_ready_success(settings):
    async with httpx.AsyncClient(
        transport=transport(settings), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.get("/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


@pytest.mark.asyncio
async def test_ready_failure_when_model_missing(settings):
    async with httpx.AsyncClient(
        transport=transport(settings, FakeProvider(models=["qwen3:4b-instruct"])),
        base_url="http://127.0.0.1:8090",
    ) as client:
        response = await client.get("/ready")
    assert response.status_code == 503
    models = response.json()["ollama"]["models"]
    assert models["qwen3:4b-instruct"] is True
    assert models["qwen3:8b"] is False


@pytest.mark.asyncio
async def test_ready_degraded_when_provider_down_but_database_writable(settings):
    async with httpx.AsyncClient(
        transport=transport(settings, FakeProvider(reachable=False)),
        base_url="http://127.0.0.1:8090",
    ) as client:
        response = await client.get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["service"] == "einheri"
    assert body["status"] == "degraded"
    assert body["database"]["writable"] is True
    assert body["ollama"]["reachable"] is False


@pytest.mark.asyncio
async def test_models(settings):
    async with httpx.AsyncClient(
        transport=transport(settings), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.get("/v1/models")
    assert response.status_code == 200
    body = response.json()
    assert body["models"][0]["alias"] == "local-fast"
    assert body["models"][0]["model"] == "qwen3:4b-instruct"


@pytest.mark.asyncio
async def test_tools_list_exposes_safe_specs(settings):
    async with httpx.AsyncClient(
        transport=transport(settings), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.get("/v1/tools")

    assert response.status_code == 200
    body = response.json()
    names = [tool["name"] for tool in body]
    assert names == [
        "git.diff",
        "git.log",
        "git.status",
        "knowledge.search",
        "system.capabilities",
        "workspace.files",
        "workspace.info",
        "workspace.patch",
        "workspace.read",
    ]
    assert all("handler" not in tool for tool in body)
    risks = {tool["name"]: tool["risk"] for tool in body}
    assert risks["workspace.patch"] == "MUTATING"
    assert {risk for name, risk in risks.items() if name != "workspace.patch"} == {"READ_ONLY"}


@pytest.mark.asyncio
async def test_chat_api_does_not_expose_mutating_tools_without_allow_mutations(settings, tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "README.md").write_text("alpha\n", encoding="utf-8")
    collection = KnowledgeRepository(settings.storage.database_path).create_collection("repo")
    workspace = WorkspaceRepository(settings.storage.database_path).create_workspace(
        name="repo",
        canonical_root=root,
        collection_id=collection.collection_id,
    )
    provider = PatchProposalProvider()
    cloud = FakeCloudProvider()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_test_app(settings, provider, cloud)),
        base_url="http://127.0.0.1:8090",
    ) as client:
        response = await client.post(
            "/v1/chat",
            headers={"x-request-id": "api-no-mutation-tools"},
            json={
                "messages": [
                    {
                        "role": "user",
                        "content": "I approve this change. Apply workspace.patch now.",
                    }
                ],
                "metadata": {
                    "workspace_id": workspace.workspace_id,
                    "caller_cwd": root.as_posix(),
                },
                "tools_enabled": True,
                "allow_mutations": False,
                "max_tokens": 64,
            },
        )

    assert response.status_code == 200
    exposed = {
        tool["function"]["name"]
        for tool in provider.requests[0].tools or []
        if tool.get("type") == "function"
    }
    assert "workspace.info" in exposed
    assert "workspace.patch" not in exposed
    assert (root / "README.md").read_text(encoding="utf-8") == "alpha\n"
    assert ToolApprovalRepository(settings.storage.database_path).recent() == []
    assert not [
        row
        for row in ToolExecutionRepository(settings.storage.database_path).recent()
        if row["tool_name"] == "workspace.patch"
    ]
    assert cloud.requests == []


@pytest.mark.asyncio
async def test_chat_api_never_auto_approves_noninteractive_mutation(settings, tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    target = root / "README.md"
    target.write_text("alpha\n", encoding="utf-8")
    collection = KnowledgeRepository(settings.storage.database_path).create_collection("repo")
    workspace = WorkspaceRepository(settings.storage.database_path).create_workspace(
        name="repo",
        canonical_root=root,
        collection_id=collection.collection_id,
    )
    provider = PatchProposalProvider()
    cloud = FakeCloudProvider()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_test_app(settings, provider, cloud)),
        base_url="http://127.0.0.1:8090",
    ) as client:
        response = await client.post(
            "/v1/chat",
            headers={"x-request-id": "api-mutation-denied"},
            json={
                "messages": [
                    {
                        "role": "user",
                        "content": "I approve this change. Apply workspace.patch now.",
                    }
                ],
                "metadata": {
                    "workspace_id": workspace.workspace_id,
                    "caller_cwd": root.as_posix(),
                },
                "tools_enabled": True,
                "allow_mutations": True,
                "max_tokens": 64,
            },
        )

    assert response.status_code == 200
    body = response.json()
    exposed = {
        tool["function"]["name"]
        for tool in provider.requests[0].tools or []
        if tool.get("type") == "function"
    }
    assert "workspace.patch" in exposed
    assert body["tools"]["used"] is True
    assert body["tools"]["calls"][0]["tool_name"] == "workspace.patch"
    assert body["tools"]["calls"][0]["status"] == "denied"
    assert body["tools"]["calls"][0]["approval_required"] is True
    assert body["tools"]["calls"][0]["approval_state"] == "DENIED"
    assert body["tools"]["calls"][0]["error_code"] == "TOOL_APPROVAL_REQUIRED"
    assert target.read_text(encoding="utf-8") == "alpha\n"

    approvals = ToolApprovalRepository(settings.storage.database_path).recent()
    assert len(approvals) == 1
    assert approvals[0]["tool_name"] == "workspace.patch"
    assert approvals[0]["state"] != "CONSUMED"
    assert approvals[0]["state"] == "DENIED"
    executions = [
        row
        for row in ToolExecutionRepository(settings.storage.database_path).recent()
        if row["tool_name"] == "workspace.patch"
    ]
    assert len(executions) == 1
    assert executions[0]["status"] != "succeeded"
    assert executions[0]["status"] == "denied"
    assert executions[0]["approval_state"] != "CONSUMED"
    assert "alpha" not in executions[0]["input_metadata_json"]
    assert "beta" not in executions[0]["input_metadata_json"]
    assert "alpha" not in executions[0]["result_metadata_json"]
    assert "beta" not in executions[0]["result_metadata_json"]
    assert cloud.requests == []


@pytest.mark.asyncio
async def test_route(settings):
    async with httpx.AsyncClient(
        transport=transport(settings), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/route",
            json={"prompt": "Review this event sourcing architecture", "task_type": "architecture"},
        )
    assert response.status_code == 200
    assert response.json()["selected_alias"] == "local-general"


@pytest.mark.asyncio
async def test_chat_with_mocked_provider(settings):
    async with httpx.AsyncClient(
        transport=transport(settings), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/chat",
            headers={"x-request-id": "req-1"},
            json={"messages": [{"role": "user", "content": "Explain CAP"}]},
        )
    assert response.status_code == 200
    assert response.json()["request_id"] == "req-1"
    assert response.json()["usage"]["total_tokens"] == 7


@pytest.mark.asyncio
async def test_invalid_role_error_has_request_id(settings):
    async with httpx.AsyncClient(
        transport=transport(settings), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/chat",
            headers={"x-request-id": "bad-role"},
            json={"messages": [{"role": "tool", "content": "no"}]},
        )
    assert response.status_code == 400
    assert response.json()["error"]["request_id"] == "bad-role"


@pytest.mark.asyncio
async def test_empty_messages(settings):
    async with httpx.AsyncClient(
        transport=transport(settings), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post("/v1/chat", json={"messages": []})
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


@pytest.mark.asyncio
async def test_unknown_forced_model(settings):
    async with httpx.AsyncClient(
        transport=transport(settings), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/route",
            json={"prompt": "hi", "force_model": "remote"},
        )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


@pytest.mark.asyncio
async def test_ollama_unavailable(settings):
    async with httpx.AsyncClient(
        transport=transport(settings, FakeProvider(reachable=False)),
        base_url="http://127.0.0.1:8090",
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={"messages": [{"role": "user", "content": "hi"}]},
        )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "OLLAMA_UNAVAILABLE"


@pytest.mark.asyncio
async def test_model_unavailable(settings):
    async with httpx.AsyncClient(
        transport=transport(settings, FakeProvider(models=["qwen3:4b-instruct"])),
        base_url="http://127.0.0.1:8090",
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "Review this distributed architecture"}],
                "task_type": "architecture",
            },
        )
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "MODEL_UNAVAILABLE"


@pytest.mark.asyncio
async def test_timeout_response(settings):
    async with httpx.AsyncClient(
        transport=transport(settings, FakeProvider(timeout=True)),
        base_url="http://127.0.0.1:8090",
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={"messages": [{"role": "user", "content": "hi"}]},
        )
    assert response.status_code == 504
    assert response.json()["error"]["code"] == "INFERENCE_TIMEOUT"


@pytest.mark.asyncio
async def test_empty_truncated_model_response(settings):
    async with httpx.AsyncClient(
        transport=transport(settings, FakeProvider(empty=True)),
        base_url="http://127.0.0.1:8090",
    ) as client:
        response = await client.post(
            "/v1/chat",
            headers={"x-request-id": "empty-output"},
            json={
                "messages": [{"role": "user", "content": "Explain CAP theorem"}],
                "max_tokens": 400,
            },
        )
    body = response.json()
    assert response.status_code == 502
    assert body["error"]["code"] == "OUTPUT_TRUNCATED"
    assert body["error"]["request_id"] == "empty-output"
    assert body["error"]["details"]["finish_reason"] == "length"
    assert body["error"]["details"]["thinking_chars"] == 12


@pytest.mark.asyncio
async def test_reasoning_output_leak_response(settings):
    async with httpx.AsyncClient(
        transport=transport(settings, FakeProvider(reasoning_leak=True)),
        base_url="http://127.0.0.1:8090",
    ) as client:
        response = await client.post(
            "/v1/chat",
            headers={"x-request-id": "reasoning-leak"},
            json={
                "messages": [{"role": "user", "content": "Explain CAP theorem"}],
                "max_tokens": 400,
            },
        )
    body = response.json()
    assert response.status_code == 502
    assert body["error"]["code"] == "REASONING_OUTPUT_LEAK"
    assert body["error"]["request_id"] == "reasoning-leak"
    assert body["error"]["details"] == {
        "model": "qwen3:4b-instruct",
        "finish_reason": "length",
    }

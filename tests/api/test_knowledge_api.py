from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from einheri.config import Settings
from einheri.main import create_test_app
from tests.fixtures.fakes import FakeProvider


def _app(tmp_path: Path, provider: FakeProvider | None = None):
    settings = Settings(
        storage={"database_path": tmp_path / "ai.db"},
        knowledge={"target_chunk_chars": 220, "chunk_overlap_chars": 20},
    )
    return create_test_app(settings, provider or FakeProvider())


@pytest.mark.asyncio
async def test_knowledge_api_collection_index_status_search_delete(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "architecture.md").write_text(
        "Einheri uses direct Ollama access for local model inference.\n",
        encoding="utf-8",
    )
    app = _app(tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8090",
    ) as client:
        create = await client.post(
            "/v1/knowledge/collections",
            json={"name": "phase3-api", "description": "test"},
        )
        listing = await client.get("/v1/knowledge/collections")
        index = await client.post(
            "/v1/knowledge/collections/phase3-api/index",
            json={"path": str(docs)},
        )
        status = await client.get("/v1/knowledge/collections/phase3-api/status")
        search = await client.post(
            "/v1/knowledge/search",
            json={
                "collection": "phase3-api",
                "query": "Which provider handles local inference?",
                "mode": "hybrid",
                "top_k": 2,
            },
        )
        delete = await client.delete("/v1/knowledge/collections/phase3-api")

    assert create.status_code == 200
    assert listing.status_code == 200
    assert index.status_code == 200
    assert index.json()["documents_indexed"] == 1
    assert status.json()["documents"] == 1
    assert search.status_code == 200
    assert search.json()["results"][0]["display_name"] == "architecture.md"
    assert delete.status_code == 204


@pytest.mark.asyncio
async def test_knowledge_api_embedding_model_missing_returns_error(tmp_path):
    docs = tmp_path / "docs"
    docs.mkdir()
    (docs / "note.md").write_text("hello\n", encoding="utf-8")
    app = _app(tmp_path, FakeProvider(models=["qwen3:4b-instruct", "qwen3:8b"]))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8090",
    ) as client:
        await client.post("/v1/knowledge/collections", json={"name": "missing-embed"})
        response = await client.post(
            "/v1/knowledge/collections/missing-embed/index",
            json={"path": str(docs)},
        )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "EMBEDDING_MODEL_UNAVAILABLE"


@pytest.mark.asyncio
async def test_knowledge_api_rejects_unrestricted_root(tmp_path):
    app = _app(tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8090",
    ) as client:
        await client.post("/v1/knowledge/collections", json={"name": "bad-root"})
        response = await client.post(
            "/v1/knowledge/collections/bad-root/index",
            json={"path": "/"},
        )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "SOURCE_SECURITY_ERROR"


@pytest.mark.asyncio
async def test_ready_reports_knowledge_without_blocking_chat_readiness(tmp_path):
    app = _app(tmp_path, FakeProvider(models=["qwen3:4b-instruct", "qwen3:8b"]))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8090",
    ) as client:
        response = await client.get("/ready")

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["knowledge"] == {
        "enabled": True,
        "embedding_model": "qwen3-embedding:0.6b",
        "embedding_available": False,
    }

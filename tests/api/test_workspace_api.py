from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from einheri.config import Settings
from einheri.main import create_test_app
from tests.fixtures.fakes import FakeProvider


def _app(tmp_path: Path):
    settings = Settings(
        storage={"database_path": tmp_path / "ai.db"},
        knowledge={"target_chunk_chars": 220, "chunk_overlap_chars": 20},
    )
    return create_test_app(settings, FakeProvider())


@pytest.mark.asyncio
async def test_workspace_api_explicit_crud_and_index(tmp_path):
    root = tmp_path / "repo"
    root.mkdir()
    (root / "README.md").write_text("Einheri workspace local knowledge.\n", encoding="utf-8")
    app = _app(tmp_path)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://127.0.0.1:8090",
    ) as client:
        create = await client.post(
            "/v1/workspaces",
            json={"name": "repo", "path": str(root)},
        )
        listing = await client.get("/v1/workspaces")
        indexed = await client.post("/v1/workspaces/repo/index")
        status = await client.get("/v1/workspaces/repo/status")
        deleted = await client.delete("/v1/workspaces/repo")

    assert create.status_code == 200
    assert create.json()["workspace"]["name"] == "repo"
    assert listing.status_code == 200
    assert listing.json()["items"][0]["name"] == "repo"
    assert indexed.status_code == 200
    assert indexed.json()["last_run"]["status"] == "completed"
    assert indexed.json()["knowledge"]["documents"] == 1
    assert status.status_code == 200
    assert status.json()["last_completed_index_run_id"] is not None
    assert deleted.status_code == 200

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from einheri.config import Settings
from einheri.mcp_gateway.tools import close_mcp_runtime_sessions
from tests.fixtures.fakes import FakeProvider


@pytest.fixture(autouse=True)
def private_runtime_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep `ein serve` runtime files (webui/runtime.py) out of the real XDG_RUNTIME_DIR."""
    runtime = tmp_path / "xdg-runtime"
    runtime.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime))


@pytest.fixture(autouse=True)
def close_mcp_sessions_after_test():
    yield
    asyncio.run(close_mcp_runtime_sessions())


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    data = Settings()
    data.storage.database_path = tmp_path / "ai.db"
    return data


@pytest.fixture
def fake_provider() -> FakeProvider:
    return FakeProvider()

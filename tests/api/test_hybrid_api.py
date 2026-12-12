from __future__ import annotations

import sqlite3
from pathlib import Path

import httpx
import pytest

from einheri.config import Settings
from einheri.main import create_test_app
from tests.fixtures.fakes import FakeCloudProvider, FakeProvider


def hybrid_settings(
    tmp_path: Path,
    *,
    escalation_mode: str = "manual",
    trust_litellm_reported_cost: bool = False,
) -> Settings:
    return Settings(
        profile="hybrid",
        cloud={
            "enabled": True,
            "gateway_url": "http://127.0.0.1:4000",
            "gateway_key": "internal-test-key",
            "escalation_mode": escalation_mode,
            "trust_litellm_reported_cost": trust_litellm_reported_cost,
            "pricing_ceiling": {
                "cloud-fast": {
                    "input_usd_per_million_tokens": "0",
                    "output_usd_per_million_tokens": "78.125",
                    "safety_multiplier": "1.25",
                    "max_output_tokens": 512,
                },
                "cloud-expert": {
                    "input_usd_per_million_tokens": "0",
                    "output_usd_per_million_tokens": "100",
                    "safety_multiplier": "1.25",
                    "max_output_tokens": 1200,
                },
            },
        },
        storage={"database_path": tmp_path / "ai.db"},
    )


def transport(settings, cloud_provider=None) -> httpx.ASGITransport:
    app = create_test_app(settings, FakeProvider(), cloud_provider or FakeCloudProvider())
    return httpx.ASGITransport(app=app)


@pytest.mark.asyncio
async def test_offline_profile_rejects_cloud_request(settings):
    async with httpx.AsyncClient(
        transport=transport(settings), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "hi"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
            },
        )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "CLOUD_DISABLED"


@pytest.mark.asyncio
async def test_cloud_direct_requires_allow_cloud(tmp_path):
    settings = hybrid_settings(tmp_path)
    async with httpx.AsyncClient(
        transport=transport(settings), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "hi"}],
                "execution_mode": "cloud_direct",
            },
        )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "CLOUD_NOT_ALLOWED"


@pytest.mark.asyncio
async def test_cloud_preview_redacts_and_does_not_call_provider(tmp_path):
    settings = hybrid_settings(tmp_path)
    cloud = FakeCloudProvider()
    async with httpx.AsyncClient(
        transport=transport(settings, cloud), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/cloud/preview",
            json={
                "messages": [{"role": "user", "content": "API_KEY=secret-value"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
                "force_model": "cloud-fast",
            },
        )
    body = response.json()
    assert response.status_code == 200
    assert body["eligible"] is True
    assert "secret-value" not in body["messages"][0]["content"]
    assert cloud.requests == []


@pytest.mark.asyncio
async def test_cloud_direct_sends_redacted_content_and_charges_unknown_cost(tmp_path):
    settings = hybrid_settings(tmp_path)
    cloud = FakeCloudProvider(actual_cost_usd=None)
    async with httpx.AsyncClient(
        transport=transport(settings, cloud), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/chat",
            headers={"x-request-id": "cloud-1"},
            json={
                "messages": [{"role": "user", "content": "API_KEY=secret-value"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
                "force_model": "cloud-fast",
            },
        )
    body = response.json()
    assert response.status_code == 200
    assert body["provider"] == "litellm"
    assert body["cloud"]["used"] is True
    assert body["cloud"]["charged_cost_usd"] == 0.05
    assert body["cloud"]["actual_cost_usd"] is None
    assert body["cloud"]["provider_reported_cost_usd"] is None
    assert "secret-value" not in cloud.requests[0].messages[0].content


@pytest.mark.asyncio
async def test_untrusted_provider_reported_cost_is_telemetry_not_settlement(tmp_path):
    settings = hybrid_settings(tmp_path)
    cloud = FakeCloudProvider(provider_reported_cost_usd=0.000014)
    async with httpx.AsyncClient(
        transport=transport(settings, cloud), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "hi"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
                "force_model": "cloud-fast",
            },
        )
    body = response.json()
    assert response.status_code == 200
    assert body["cloud"]["reserved_cost_usd"] == 0.05
    assert body["cloud"]["provider_reported_cost_usd"] == 0.000014
    assert body["cloud"]["actual_cost_usd"] is None
    assert body["cloud"]["charged_cost_usd"] == 0.05
    with sqlite3.connect(settings.storage.database_path) as connection:
        row = connection.execute(
            """
            SELECT provider_reported_cost_usd, actual_cost_usd, reserved_cost_usd
            FROM ai_attempts
            WHERE is_cloud = 1
            """
        ).fetchone()
    assert row == (0.000014, None, 0.05)


@pytest.mark.asyncio
async def test_trusted_provider_reported_cost_is_used_for_settlement(tmp_path):
    settings = hybrid_settings(tmp_path, trust_litellm_reported_cost=True)
    cloud = FakeCloudProvider(provider_reported_cost_usd=0.000014)
    async with httpx.AsyncClient(
        transport=transport(settings, cloud), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "hi"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
                "force_model": "cloud-fast",
            },
        )
    body = response.json()
    assert response.status_code == 200
    assert body["cloud"]["provider_reported_cost_usd"] == 0.000014
    assert body["cloud"]["actual_cost_usd"] == 0.000014
    assert body["cloud"]["charged_cost_usd"] == 0.000014
    with sqlite3.connect(settings.storage.database_path) as connection:
        row = connection.execute(
            """
            SELECT provider_reported_cost_usd, actual_cost_usd, reserved_cost_usd
            FROM ai_attempts
            WHERE is_cloud = 1
            """
        ).fetchone()
    assert row == (0.000014, 0.000014, 0.05)


@pytest.mark.asyncio
async def test_secret_sensitivity_blocks_cloud(tmp_path):
    settings = hybrid_settings(tmp_path)
    async with httpx.AsyncClient(
        transport=transport(settings), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "hi"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
                "sensitivity": "secret",
            },
        )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "SENSITIVE_CONTENT_BLOCKED"


@pytest.mark.asyncio
async def test_manual_local_first_does_not_auto_escalate(tmp_path):
    settings = hybrid_settings(tmp_path, escalation_mode="manual")
    cloud = FakeCloudProvider()
    async with httpx.AsyncClient(
        transport=transport(settings, cloud), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            "Review this distributed architecture, compare trade-offs, "
                            "and design a multi-step migration plan."
                        ),
                    }
                ],
                "execution_mode": "local_first",
                "allow_cloud": True,
                "task_type": "architecture",
            },
        )
    assert response.status_code == 200
    assert response.json()["provider"] == "ollama"
    assert cloud.requests == []


@pytest.mark.asyncio
async def test_auto_local_first_escalates_by_complexity(tmp_path):
    settings = hybrid_settings(tmp_path, escalation_mode="auto")
    cloud = FakeCloudProvider(actual_cost_usd=0.01)
    async with httpx.AsyncClient(
        transport=transport(settings, cloud), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={
                "messages": [
                    {
                        "role": "user",
                        "content": (
                            "Review this distributed architecture, compare trade-offs, "
                            "and design a multi-step migration plan."
                        ),
                    }
                ],
                "execution_mode": "local_first",
                "allow_cloud": True,
                "task_type": "architecture",
            },
        )
    assert response.status_code == 200
    assert response.json()["provider"] == "litellm"
    assert response.json()["routing"]["trigger"] == "complexity_threshold"


@pytest.mark.asyncio
async def test_hybrid_ready_degraded_when_gateway_down(tmp_path):
    settings = hybrid_settings(tmp_path)
    cloud = FakeCloudProvider(reachable=False)
    async with httpx.AsyncClient(
        transport=transport(settings, cloud), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.get("/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "degraded"
    assert response.json()["cloud"]["gateway_reachable"] is False


@pytest.mark.asyncio
async def test_cloud_review_exactly_one_cloud_call(tmp_path):
    settings = hybrid_settings(tmp_path)
    cloud = FakeCloudProvider(actual_cost_usd=0.01)
    async with httpx.AsyncClient(
        transport=transport(settings, cloud), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "Review this design."}],
                "execution_mode": "local_then_cloud_review",
                "allow_cloud": True,
            },
        )
    body = response.json()
    assert response.status_code == 200
    assert body["provider"] == "litellm"
    assert len(cloud.requests) == 1
    assert len(body["attempts"]) == 2
    assert cloud.requests[0].messages[-1].role == "assistant"


@pytest.mark.asyncio
async def test_cloud_failure_local_fallback(tmp_path):
    settings = hybrid_settings(tmp_path)
    cloud = FakeCloudProvider(fail=True)
    async with httpx.AsyncClient(
        transport=transport(settings, cloud), base_url="http://127.0.0.1:8090"
    ) as client:
        fallback = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "Review this design."}],
                "execution_mode": "local_then_cloud_review",
                "allow_cloud": True,
                "fallback_to_local": True,
            },
        )
        no_fallback = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "Review this design."}],
                "execution_mode": "local_then_cloud_review",
                "allow_cloud": True,
            },
        )
    assert fallback.status_code == 200
    assert fallback.json()["provider"] == "ollama"
    assert fallback.json()["cloud"]["fallback_to_local"] is True
    assert fallback.json()["cloud"]["error_code"] == "CLOUD_PROVIDER_ERROR"
    assert fallback.json()["attempts"][1]["status"] == "error"
    assert no_fallback.status_code == 502
    assert no_fallback.json()["error"]["code"] == "CLOUD_PROVIDER_ERROR"
    assert len(cloud.requests) == 2


@pytest.mark.asyncio
async def test_missing_hard_pricing_ceiling_rejects_cloud_execution(tmp_path):
    settings = Settings(
        profile="hybrid",
        cloud={
            "enabled": True,
            "gateway_url": "http://127.0.0.1:4000",
            "gateway_key": "internal-test-key",
        },
        storage={"database_path": tmp_path / "ai.db"},
    )
    cloud = FakeCloudProvider()
    async with httpx.AsyncClient(
        transport=transport(settings, cloud), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "hi"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
            },
        )
    assert response.status_code == 402
    assert response.json()["error"]["code"] == "CLOUD_BUDGET_EXCEEDED"
    assert cloud.requests == []


@pytest.mark.asyncio
async def test_requested_output_limit_above_alias_max_rejected(tmp_path):
    settings = hybrid_settings(tmp_path)
    cloud = FakeCloudProvider()
    async with httpx.AsyncClient(
        transport=transport(settings, cloud), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "hi"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
                "force_model": "cloud-fast",
                "max_tokens": 513,
            },
        )
    assert response.status_code == 402
    assert response.json()["error"]["code"] == "CLOUD_BUDGET_EXCEEDED"
    assert cloud.requests == []


@pytest.mark.asyncio
async def test_untrusted_cost_above_reservation_does_not_block_alias(tmp_path):
    settings = hybrid_settings(tmp_path)
    cloud = FakeCloudProvider(provider_reported_cost_usd=0.06)
    async with httpx.AsyncClient(
        transport=transport(settings, cloud), base_url="http://127.0.0.1:8090"
    ) as client:
        first = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "hi"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
                "force_model": "cloud-fast",
            },
        )
        second = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "hi again"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
                "force_model": "cloud-fast",
            },
        )
    assert first.status_code == 200
    assert first.json()["cloud"]["provider_reported_cost_usd"] == 0.06
    assert first.json()["cloud"]["actual_cost_usd"] is None
    assert first.json()["cloud"]["charged_cost_usd"] == 0.05
    assert second.status_code == 200
    with sqlite3.connect(settings.storage.database_path) as connection:
        signal = connection.execute(
            """
            SELECT entry_type FROM cloud_budget_ledger
            WHERE entry_type = 'budget_estimate_breach'
            """
        ).fetchone()
    assert signal is None


@pytest.mark.asyncio
async def test_trusted_actual_cost_above_reservation_blocks_alias_until_restart(tmp_path):
    settings = hybrid_settings(tmp_path, trust_litellm_reported_cost=True)
    cloud = FakeCloudProvider(provider_reported_cost_usd=0.06)
    async with httpx.AsyncClient(
        transport=transport(settings, cloud), base_url="http://127.0.0.1:8090"
    ) as client:
        first = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "hi"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
                "force_model": "cloud-fast",
            },
        )
        second = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": "hi again"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
                "force_model": "cloud-fast",
            },
        )
    assert first.status_code == 200
    assert first.json()["cloud"]["reserved_cost_usd"] == 0.05
    assert first.json()["cloud"]["provider_reported_cost_usd"] == 0.06
    assert first.json()["cloud"]["actual_cost_usd"] == 0.06
    assert first.json()["cloud"]["charged_cost_usd"] == 0.06
    assert second.status_code == 402
    assert second.json()["error"]["details"]["budget_signal"] == "budget_estimate_breach"
    with sqlite3.connect(settings.storage.database_path) as connection:
        signal = connection.execute(
            """
            SELECT entry_type FROM cloud_budget_ledger
            WHERE entry_type = 'budget_estimate_breach'
            """
        ).fetchone()
    assert signal is not None


@pytest.mark.asyncio
async def test_secret_absence_from_telemetry(tmp_path):
    settings = hybrid_settings(tmp_path)
    secret = "synthetic-secret-value"
    async with httpx.AsyncClient(
        transport=transport(settings, FakeCloudProvider()), base_url="http://127.0.0.1:8090"
    ) as client:
        response = await client.post(
            "/v1/cloud/preview",
            json={
                "messages": [{"role": "user", "content": f"API_KEY={secret}"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
                "force_model": "cloud-fast",
            },
        )
    assert response.status_code == 200
    assert secret not in response.text
    with sqlite3.connect(settings.storage.database_path) as connection:
        dump = "\n".join(connection.iterdump())
    assert secret not in dump


@pytest.mark.asyncio
async def test_secret_absence_from_logs(tmp_path, caplog):
    settings = hybrid_settings(tmp_path)
    secret = "synthetic-secret-value"
    async with httpx.AsyncClient(
        transport=transport(settings, FakeCloudProvider(actual_cost_usd=0.01)),
        base_url="http://127.0.0.1:8090",
    ) as client:
        response = await client.post(
            "/v1/chat",
            json={
                "messages": [{"role": "user", "content": f"API_KEY={secret}"}],
                "execution_mode": "cloud_direct",
                "allow_cloud": True,
                "force_model": "cloud-fast",
            },
        )
    assert response.status_code == 200
    assert secret not in response.text
    assert secret not in caplog.text

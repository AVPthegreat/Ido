"""TR-010: /metrics (Prometheus text) and /api/admin/spend."""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from ido.api.app import create_app
from ido.db.models import LlmSpend, utcnow_naive

AUTH = {"Authorization": "Bearer test-admin-token"}


@pytest.fixture
def client(db_session) -> TestClient:
    db_session.add(
        LlmSpend(
            created_at=utcnow_naive(),
            role="security",
            model="anthropic/claude-sonnet-5-5",
            prompt_tokens=1000,
            completion_tokens=100,
            cost_usd=0.003,
            latency_ms=900.0,
        )
    )
    db_session.commit()
    return TestClient(create_app(), raise_server_exceptions=False)


def test_metrics_requires_admin_token_by_default(client: TestClient) -> None:
    assert client.get("/metrics").status_code == 401
    assert client.get("/metrics", headers={"Authorization": "Bearer nope"}).status_code == 403


def test_metrics_exposes_spend_tokens_latency_and_http(client: TestClient) -> None:
    client.get("/healthz")
    body = client.get("/metrics", headers=AUTH).text
    labels = 'role="security",model="anthropic/claude-sonnet-5-5"'
    assert f"ido_llm_calls_total{{{labels}}} 1" in body
    assert f"ido_llm_tokens_total{{{labels}}} 1100" in body
    assert f"ido_llm_cost_usd_total{{{labels}}} 0.003000" in body
    assert f"ido_llm_latency_ms_sum{{{labels}}} 900.0" in body
    assert 'ido_llm_spend_usd{window="month"} 0.003000' in body
    assert 'ido_llm_cap_usd{window="month"} 15.0' in body
    assert 'ido_http_requests_total{method="GET",route="/healthz",status="200"}' in body
    assert "ido_finding_confidence_count 0" in body
    assert 'ido_queue_depth{queue="review"} -1' in body  # Redis down in tests: still renders


def test_metrics_public_switch(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from ido.core.config import get_settings

    monkeypatch.setenv("IDO_METRICS_PUBLIC", "true")
    get_settings.cache_clear()
    assert client.get("/metrics").status_code == 200


def test_spend_endpoint(client: TestClient) -> None:
    assert client.get("/api/admin/spend").status_code == 401
    data = client.get("/api/admin/spend", headers=AUTH).json()
    assert data["month"]["spent"] == pytest.approx(0.003)
    assert data["month"]["cap"] == 15.0
    assert data["routing"]["security"] == "anthropic/claude-sonnet-5-5"
    assert data["routing"]["logic"] == "anthropic/claude-haiku-5-5"
    assert data["month_by_model_role"][0]["calls"] == 1


def test_readyz_is_status_only_and_check_config_has_the_setup(monkeypatch, capsys) -> None:
    """The public /readyz names no setup (LLM, pipeline, env vars);
    `ido check-config` does."""
    import sys

    from ido.api.deps import ComponentHealth, db_readiness, redis_readiness
    from ido.cli import main
    from ido.core.config import get_settings

    app = create_app()
    app.dependency_overrides[db_readiness] = lambda: ComponentHealth("postgres", True)
    app.dependency_overrides[redis_readiness] = lambda: ComponentHealth("redis", True)
    response = TestClient(app).get("/readyz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "checks": {"postgres": "ok", "redis": "ok"}}
    assert "IDO_" not in response.text

    monkeypatch.setattr(sys, "argv", ["ido", "check-config"])
    get_settings.cache_clear()
    try:
        main()
    finally:
        get_settings.cache_clear()
    out = capsys.readouterr().out
    assert "pipeline              = single" in out  # pinned by the test env
    assert "static_only           = False" in out

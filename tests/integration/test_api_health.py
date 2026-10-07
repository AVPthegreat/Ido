"""Health endpoints via TestClient with readiness dependencies faked.

No network: db_readiness/redis_readiness are overridden per test.
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from ido.api.app import create_app
from ido.api.deps import ComponentHealth, db_readiness, redis_readiness


def make_client(db_ok: bool, redis_ok: bool) -> TestClient:
    app = create_app()
    app.dependency_overrides[db_readiness] = lambda: ComponentHealth(
        "postgres", db_ok, "ok" if db_ok else "connection refused"
    )
    app.dependency_overrides[redis_readiness] = lambda: ComponentHealth(
        "redis", redis_ok, "ok" if redis_ok else "connection refused"
    )
    return TestClient(app, raise_server_exceptions=False)


def test_healthz_is_alive() -> None:
    client = make_client(db_ok=False, redis_ok=False)
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_readyz_ok_when_dependencies_up() -> None:
    client = make_client(db_ok=True, redis_ok=True)
    response = client.get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["checks"] == {"postgres": "ok", "redis": "ok"}


def test_readyz_503_when_postgres_down() -> None:
    client = make_client(db_ok=False, redis_ok=True)
    response = client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["postgres"].startswith("down:")


def test_readyz_503_when_redis_down() -> None:
    client = make_client(db_ok=True, redis_ok=False)
    response = client.get("/readyz")
    assert response.status_code == 503
    assert response.json()["checks"]["redis"].startswith("down:")


def test_request_id_header_present() -> None:
    client = make_client(db_ok=True, redis_ok=True)
    response = client.get("/healthz")
    assert response.headers.get("x-request-id")

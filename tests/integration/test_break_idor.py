"""Red team (docs/BREAK_REPORT.md): a key scoped to one repository sweeps EVERY
/api/v1 route that takes an id, with the ids of another tenant's rows, and
every list route. Nothing of the other repository may come back.

The sweep reads the route table from the OpenAPI spec, so a route added later
is attacked too (an id-taking route missing from ID_SOURCES fails the test).
"""

from __future__ import annotations

import re

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from ido.db.models import Finding, PullRequest, Repository, Review, ReviewJob

VICTIM = "ido-demo/payments-api"
ATTACKER_REPO = "ido-demo/web-frontend"

# path parameter -> how to find a victim id for it
ID_SOURCES = {
    "repository_id",
    "pr_id",
    "finding_id",
    "job_id",
    "team_id",
    "invite_id",
    "user_id",
    "refund_id",
    "concept_id",
    "key_id",
    "provider_name",
}
# routes that are public or authenticate by a signature of their own (tested elsewhere)
NOT_KEY_AUTH = {
    "/api/v1/auth/methods",
    "/api/v1/auth/github/start",
    "/api/v1/auth/github/callback",
    "/api/v1/auth/github/exchange",
    "/api/v1/webhooks/github",
    "/api/v1/billing/config",
}


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, db_session):
    from ido.api.app import app
    from ido.api.v1.ratelimit import limiter
    from ido.core.config import get_settings
    from ido.demo.seed import seed_demo

    # the sweep sends hundreds of requests: a 429 would hide a leak, so lift the caps
    for var in ("API_RATE_LIMIT_PER_MINUTE", "API_WRITE_RATE_LIMIT_PER_MINUTE"):
        monkeypatch.setenv(f"IDO_{var}", "100000")
    monkeypatch.setenv("IDO_API_AUTH_FAILURES_PER_MINUTE", "100000")
    get_settings.cache_clear()
    limiter.reset()
    monkeypatch.setattr("ido.api.v1.routes.enqueue_review_job", lambda j: None)
    seed_demo(db_session)
    db_session.commit()
    with TestClient(app) as c:
        yield c, db_session
    limiter.reset()


def _token(session, login: str, role: str, repos) -> str:
    from ido.api.v1.auth import create_api_key, create_user

    user = create_user(session, login, role, repos)
    _, token = create_api_key(session, user)
    session.commit()
    return token


def _victim_ids(session) -> dict[str, list[str]]:
    repo = session.scalar(select(Repository).where(Repository.full_name == VICTIM))
    assert repo is not None
    prs = list(session.scalars(select(PullRequest.id).where(PullRequest.repository_id == repo.id)))
    findings = list(
        session.scalars(
            select(Finding.id)
            .join(Review, Finding.review_id == Review.id)
            .where(Review.pull_request_id.in_(prs))
        )
    )
    jobs = list(session.scalars(select(ReviewJob.id).where(ReviewJob.pull_request_id.in_(prs))))
    assert prs and findings and jobs, "demo seed changed: victim needs PRs, findings, jobs"
    small = [str(i) for i in range(1, 6)]
    return {
        "repository_id": [str(repo.id)],
        "pr_id": [str(i) for i in prs],
        "finding_id": [str(i) for i in findings],
        "job_id": [str(i) for i in jobs],
        "team_id": small,
        "invite_id": small,
        "user_id": small,
        "refund_id": small,
        "concept_id": ["sql-injection"],
        "key_id": small,
        "provider_name": ["stripe"],
    }


def _expand(path: str, ids: dict[str, list[str]]) -> list[str]:
    params = re.findall(r"{(\w+)}", path)
    for p in params:
        assert p in ID_SOURCES, f"new id-taking route {path}: add {p} to the IDOR sweep"
    out = [path]
    for p in params:
        out = [u.replace("{" + p + "}", v) for u in out for v in ids[p][:3]]
    return out


def test_scoped_viewer_and_admin_keys_never_see_the_other_repository(env) -> None:
    from ido.api.app import app

    c, s = env
    ids = _victim_ids(s)
    victim_markers = {VICTIM, "payments-api"}
    tokens = {
        "viewer": _token(s, "mallory-v", "VIEWER", [ATTACKER_REPO]),
        "reviewer": _token(s, "mallory-r", "REVIEWER", [ATTACKER_REPO]),
    }
    spec = app.openapi()
    probed = ok = 0
    for path, ops in spec["paths"].items():
        if not path.startswith("/api/v1") or path in NOT_KEY_AUTH:
            continue
        for method in ops:
            for url in _expand(path, ids):
                for who, token in tokens.items():
                    h = {"Authorization": f"Bearer {token}"}
                    resp = c.request(method.upper(), url, headers=h, json={})
                    probed += 1
                    assert resp.status_code != 429, "rate limit hid the sweep"
                    if resp.status_code >= 500:
                        pytest.fail(
                            f"{who} {method} {url} -> {resp.status_code}: {resp.text[:300]}"
                        )
                    if 200 <= resp.status_code < 300:
                        ok += 1
                        text = resp.text
                        leaked = [m for m in victim_markers if m in text]
                        assert not leaked, f"{who} {method} {url} leaked {leaked}: {text[:300]}"
    assert probed > 100 and ok > 20  # the lists answered, empty of the victim


def test_unauthenticated_sweep_gets_401_everywhere(env) -> None:
    from ido.api.app import app

    c, s = env
    ids = _victim_ids(s)
    for path, ops in app.openapi()["paths"].items():
        if not path.startswith("/api/v1") or path in NOT_KEY_AUTH:
            continue
        if path.startswith("/api/v1/webhooks/billing") or path.startswith("/api/v1/concepts"):
            continue  # signed provider webhook / public glossary
        for method in ops:
            for url in _expand(path, ids)[:1]:
                resp = c.request(method.upper(), url, json={})
                assert resp.status_code in (401, 403), f"{method} {url} -> {resp.status_code}"
                assert "payments-api" not in resp.text

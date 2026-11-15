"""GET /api/v1/stats/spend: usage and LLM spend per day, repository and role,
with tenant isolation (a key limited to repo A never sees repo B's money)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from ido.db.models import (
    Finding,
    FixRequest,
    Installation,
    LlmSpend,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
    utcnow_naive,
)


@pytest.fixture
def env(db_session):
    from ido.api.app import app
    from ido.api.v1.ratelimit import limiter

    limiter.reset()
    with TestClient(app) as c:
        yield c, db_session
    limiter.reset()


def _key(session, login: str, role: str, repos=None) -> str:
    from ido.api.v1.auth import create_api_key, create_user

    user = create_user(session, login, role, repos)
    _, token = create_api_key(session, user)
    session.commit()
    return token


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _repo(s, name: str, gh_id: int) -> tuple[Repository, PullRequest]:
    inst = s.query(Installation).first()
    if inst is None:
        inst = Installation(installation_id=1, account_login="org", account_type="Organization")
        s.add(inst)
        s.flush()
    repo = Repository(github_repo_id=gh_id, installation_id=inst.id, full_name=name)
    s.add(repo)
    s.flush()
    pr = PullRequest(repository_id=repo.id, number=gh_id, head_sha="a" * 40)
    s.add(pr)
    s.flush()
    return repo, pr


def _review(s, pr: PullRequest, at, costs: list[float], role="reviewer", model="m-sonnet"):
    job = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha="a" * 40)
    s.add(job)
    s.flush()
    for i, cost in enumerate(costs):
        s.add(
            LlmSpend(
                created_at=at + timedelta(seconds=i),
                review_job_id=job.id,
                role=role,
                model=model,
                prompt_tokens=1000,
                completion_tokens=100,
                cost_usd=cost,
            )
        )
    s.flush()
    return job


def _seed(s):
    now = utcnow_naive()
    today = now.replace(hour=0, minute=0, second=1, microsecond=0)
    a_repo, a_pr = _repo(s, "org/alpha", 101)
    b_repo, b_pr = _repo(s, "org/beta", 102)
    _review(s, a_pr, today, [0.01, 0.005])  # alpha today: 0.015
    _review(s, a_pr, today - timedelta(days=2), [0.02])  # alpha 2 days ago
    _review(s, b_pr, today, [0.10], role="security", model="m-haiku")  # beta today
    _review(s, b_pr, today - timedelta(days=200), [5.0])  # far outside any window
    # a one-click fix on alpha, attributed through fix -> finding -> review -> PR
    job = _review(s, a_pr, today, [])
    review = Review(review_job_id=job.id, pull_request_id=a_pr.id, commit_sha="a" * 40)
    s.add(review)
    s.flush()
    finding = Finding(
        review_id=review.id,
        external_key="F-SPND1",
        category="security",
        severity="high",
        file_path="x.py",
        line_start=1,
        line_end=1,
        title="t",
    )
    s.add(finding)
    s.flush()
    s.add(FixRequest(external_key="FX-SPND1", finding_id=finding.id, requested_by_login="alice"))
    s.add(
        LlmSpend(
            created_at=today, fix_request_id="FX-SPND1", role="fix", model="m-sonnet", cost_usd=0.03
        )
    )
    # a manual run with no job: unattributed
    s.add(LlmSpend(created_at=today, role="reviewer", model="m-sonnet", cost_usd=0.002))
    s.commit()


class TestSpend:
    def test_needs_a_key(self, env) -> None:
        c, _ = env
        assert c.get("/api/v1/stats/spend").status_code == 401

    def test_admin_sees_everything(self, env) -> None:
        c, s = env
        _seed(s)
        body = c.get("/api/v1/stats/spend?days=7", headers=_h(_key(s, "root", "REPO_ADMIN"))).json()

        assert body["scope"] == "all" and body["days"] == 7
        assert len(body["daily"]) == 7
        assert body["daily"][-1]["costUsd"] == pytest.approx(0.015 + 0.10 + 0.03)
        assert body["daily"][-1]["reviews"] == 2
        assert body["daily"][-3]["costUsd"] == pytest.approx(0.02)

        repos = {r["fullName"]: r for r in body["byRepository"]}
        assert list(repos) == ["org/beta", "org/alpha"]  # most expensive first
        alpha = repos["org/alpha"]
        assert alpha["reviews"] == 2 and alpha["fixes"] == 1
        assert alpha["costUsd"] == pytest.approx(0.015 + 0.02 + 0.03)
        assert alpha["avgReviewUsd"] == pytest.approx((0.015 + 0.02) / 2)
        assert repos["org/beta"]["costUsd"] == pytest.approx(0.10)  # the 200-day-old run is out

        assert body["reviews"]["count"] == 3
        assert body["reviews"]["medianUsd"] == pytest.approx(0.02)
        assert body["reviews"]["maxUsd"] == pytest.approx(0.10)
        assert body["unattributedUsd"] == pytest.approx(0.002)

        assert body["today"]["spent"] == pytest.approx(0.015 + 0.10 + 0.03 + 0.002)
        assert body["today"]["cap"] == 2.0
        assert body["today"]["remaining"] == pytest.approx(2.0 - body["today"]["spent"])
        roles = {(r["role"], r["model"]): r for r in body["byRoleModel"]}
        assert roles[("security", "m-haiku")]["costUsd"] == pytest.approx(0.10)
        assert body["caps"]["perReviewUsd"] == 0.5

    def test_scoped_key_sees_only_its_repositories(self, env) -> None:
        c, s = env
        _seed(s)
        token = _key(s, "alpha-dev", "VIEWER", repos=["org/alpha"])
        body = c.get("/api/v1/stats/spend", headers=_h(token)).json()

        assert body["scope"] == "repositories"
        assert [r["fullName"] for r in body["byRepository"]] == ["org/alpha"]
        assert body["today"]["spent"] == pytest.approx(0.015 + 0.03)
        # shared caps, org totals and unattributed money would leak other tenants' usage
        assert body["today"]["cap"] is None and body["today"]["remaining"] is None
        assert body["month"]["cap"] is None
        assert body["unattributedUsd"] is None
        assert all(r["model"] != "m-haiku" for r in body["byRoleModel"])
        assert sum(d["costUsd"] for d in body["daily"]) == pytest.approx(0.015 + 0.02 + 0.03)

    def test_empty_install_and_bounds(self, env) -> None:
        c, s = env
        token = _key(s, "root", "REPO_ADMIN")
        body = c.get("/api/v1/stats/spend", headers=_h(token)).json()
        assert body["byRepository"] == [] and body["reviews"]["count"] == 0
        assert body["reviews"]["avgUsd"] is None
        assert len(body["daily"]) == 30 and all(d["costUsd"] == 0 for d in body["daily"])
        assert c.get("/api/v1/stats/spend?days=0", headers=_h(token)).status_code in (400, 422)
        assert c.get("/api/v1/stats/spend?days=91", headers=_h(token)).status_code in (400, 422)

    def test_money_lands_on_the_day_of_each_call(self, env) -> None:
        """A review that spans midnight UTC is split across both days, counted once."""
        c, s = env
        _, pr = _repo(s, "org/gamma", 103)
        today = utcnow_naive().replace(hour=0, minute=0, second=0, microsecond=0)
        job = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha="a" * 40)
        s.add(job)
        s.flush()
        for at, cost in (
            (today - timedelta(seconds=2), 0.01),
            (today + timedelta(seconds=2), 0.03),
        ):
            s.add(
                LlmSpend(
                    created_at=at, review_job_id=job.id, role="reviewer", model="m", cost_usd=cost
                )
            )
        s.commit()
        body = c.get("/api/v1/stats/spend?days=7", headers=_h(_key(s, "root", "REPO_ADMIN"))).json()

        assert body["daily"][-2]["costUsd"] == pytest.approx(0.01)
        assert body["daily"][-1]["costUsd"] == pytest.approx(0.03)
        assert [d["reviews"] for d in body["daily"][-2:]] == [1, 0]
        assert body["reviews"]["count"] == 1
        assert body["today"]["spent"] == pytest.approx(0.03)
        assert body["unattributedUsd"] == 0

    def test_role_table_includes_fixes_and_sums_to_the_total(self, env) -> None:
        c, s = env
        _seed(s)
        body = c.get("/api/v1/stats/spend?days=7", headers=_h(_key(s, "root", "REPO_ADMIN"))).json()
        roles = {r["role"]: r for r in body["byRoleModel"]}
        assert roles["fix"]["costUsd"] == pytest.approx(0.03)
        assert sum(r["costUsd"] for r in body["byRoleModel"]) == pytest.approx(
            sum(r["costUsd"] for r in body["byRepository"])
        )

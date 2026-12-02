"""The dashboard rework's API: stable PR order and filters, review modes, PR review
history, /stats/overview, repository sort/filter, audit filters/context/facets,
and the spend/acceptance additions, with period math and tenant isolation."""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from ido.db.models import (
    AuditEvent,
    Finding,
    Installation,
    LlmSpend,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
    utcnow_naive,
)
from ido.llm.budget import day_start


@pytest.fixture
def env(db_session):
    from ido.api.app import app
    from ido.api.v1.ratelimit import limiter

    limiter.reset()
    with TestClient(app) as c:
        yield c, db_session
    limiter.reset()


def _key(session, login: str, role: str = "VIEWER", repos=None) -> str:
    from ido.api.v1.auth import create_api_key, create_user

    user = create_user(session, login, role, repos)
    _, token = create_api_key(session, user)
    session.commit()
    return token


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _repo(s, name: str, gh_id: int) -> Repository:
    inst = s.query(Installation).first()
    if inst is None:
        inst = Installation(installation_id=1, account_login="org", account_type="Organization")
        s.add(inst)
        s.flush()
    repo = Repository(github_repo_id=gh_id, installation_id=inst.id, full_name=name)
    s.add(repo)
    s.flush()
    return repo


def _pr(s, repo: Repository, number: int, title: str = "") -> PullRequest:
    pr = PullRequest(
        repository_id=repo.id, number=number, head_sha="a" * 40, title=title or f"PR {number}"
    )
    s.add(pr)
    s.flush()
    return pr


def _job(s, pr: PullRequest, *, status="succeeded", at=None, minutes=3.0) -> ReviewJob:
    at = at or utcnow_naive()
    job = ReviewJob(
        pull_request_id=pr.id,
        commit_sha="a" * 40,
        status=status,
        enqueued_at=at,
        finished_at=at + timedelta(minutes=minutes) if status == "succeeded" else None,
    )
    s.add(job)
    s.flush()
    return job


def _review(
    s,
    pr: PullRequest,
    *,
    at=None,
    models=None,
    status="posted",
    findings=(),
    job=None,
    cost=None,
    events=(),
) -> Review:
    """findings: (severity, gate_status) pairs. events: (action, payload) on the job."""
    at = at or utcnow_naive()
    job = job or _job(s, pr, at=at)
    review = Review(
        review_job_id=job.id,
        pull_request_id=pr.id,
        commit_sha=uuid.uuid4().hex,
        models=models or {"pipeline": "multi"},
        status=status,
        created_at=at,
        comment_id=123 if status == "posted" else None,
    )
    s.add(review)
    s.flush()
    for i, (sev, gate) in enumerate(findings):
        s.add(
            Finding(
                review_id=review.id,
                external_key=f"F-{uuid.uuid4().hex[:8]}",
                category="security" if i % 2 == 0 else "correctness",
                severity=sev,
                file_path="a.py",
                line_start=1,
                line_end=1,
                title=f"{sev} thing",
                gate_status=gate,
                comment_id=1 if gate != "rejected" else None,
                created_at=at,
            )
        )
    if cost is not None:
        s.add(
            LlmSpend(created_at=at, review_job_id=job.id, role="reviewer", model="m", cost_usd=cost)
        )
    for action, payload in events:
        s.add(
            AuditEvent(
                actor="ido-worker",
                action=action,
                entity_type="review_job",
                entity_id=str(job.id),
                job_id=job.id,
                payload=payload,
                occurred_at=at,
            )
        )
    s.flush()
    return review


BUDGET_MODELS = {
    "pipeline": "multi",
    "degraded": "static_only",
    "budget": {
        "caps": {"per_installation_day_usd": 1.0},
        "exceeded": {
            "cap": "per_installation_day_usd",
            "detail": "projected $1.0152 > cap $1.00",
        },
    },
}
OVERSIZED_MODELS = {"pipeline": "multi", "degraded": "static_only"}
OVERSIZED_EVENT = (
    "diff_oversized",
    {"changed_lines": 1147, "files": 23, "max_lines": 1000, "max_files": 20},
)
SKIP_MODELS = {"incremental": {"mode": "skip", "skip": "nothing_new"}}


# --- review mode -------------------------------------------------------------------------


class TestReviewMode:
    def test_modes_and_reasons(self, db_session) -> None:
        from ido.api.v1.views import review_modes

        s = db_session
        pr = _pr(s, _repo(s, "o/a", 1), 1)
        ai = _review(s, pr)
        budget = _review(s, pr, models=BUDGET_MODELS)
        big = _review(s, pr, models=OVERSIZED_MODELS, events=[OVERSIZED_EVENT])
        skipped = _review(s, pr, models=SKIP_MODELS, status="skipped")
        config = _review(
            s, pr, models=OVERSIZED_MODELS, events=[("static_only_mode", {"degraded": "x"})]
        )
        down = _review(s, pr, models=OVERSIZED_MODELS, events=[("llm_unavailable", {})])
        partial = _review(s, pr, models={"degraded": "partial"}, events=[("llm_unavailable", {})])
        modes = review_modes(s, [ai, budget, big, skipped, config, down, partial])
        assert modes[ai.id] == ("ai", None)
        assert modes[budget.id] == (
            "static_only_budget",
            "Today's AI cost cap for this installation ($1.00) was reached, so only the "
            "free static tools ran.",
        )
        assert modes[big.id][0] == "static_only_oversized"
        assert "1,147 changed lines" in modes[big.id][1]
        assert "1,000 lines" in modes[big.id][1]
        assert modes[skipped.id] == ("skipped", "Nothing new to review on this push.")
        assert modes[config.id] == (
            "static_only_config",
            "This server runs in static-analysis-only mode.",
        )
        assert modes[down.id][0] == "static_only_llm_error"
        assert modes[partial.id][0] == "ai"

    def test_budget_reason_from_detail_when_caps_missing(self, db_session) -> None:
        from ido.api.v1.views import review_mode

        s = db_session
        pr = _pr(s, _repo(s, "o/a", 1), 1)
        models = {
            "degraded": "static_only",
            "budget": {"exceeded": {"cap": "per_installation_day_usd", "detail": "x > cap $2.50"}},
        }
        mode, reason = review_mode(_review(s, pr, models=models), {})
        assert mode == "static_only_budget"
        assert "($2.50)" in reason


# --- pull requests -------------------------------------------------------------------------


class TestPullRequests:
    def test_default_order_is_stable_newest_first(self, env) -> None:
        client, s = env
        repo = _repo(s, "o/a", 1)
        old, mid, new = (_pr(s, repo, n) for n in (1, 2, 3))
        s.commit()
        token = _key(s, "boss", "REPO_ADMIN")
        ids = [
            p["id"] for p in client.get("/api/v1/pull-requests", headers=_h(token)).json()["data"]
        ]
        assert ids == [new.id, mid.id, old.id]
        old.updated_at = utcnow_naive() + timedelta(hours=1)
        old.title = "bumped"
        s.commit()
        again = client.get("/api/v1/pull-requests", headers=_h(token)).json()["data"]
        assert [p["id"] for p in again] == ids
        by_update = client.get("/api/v1/pull-requests?sort=updated", headers=_h(token)).json()
        assert by_update["data"][0]["id"] == old.id

    def test_filters_and_new_fields(self, env) -> None:
        client, s = env
        repo = _repo(s, "o/a", 1)
        crit = _pr(s, repo, 1)
        _review(s, crit, at=utcnow_naive() - timedelta(days=2), findings=[("low", "passed")])
        _review(s, crit, findings=[("critical", "passed"), ("high", "rejected")])
        clean = _pr(s, repo, 2)
        _review(s, clean, findings=[("high", "rejected")], models=BUDGET_MODELS)
        running = _pr(s, repo, 3)
        _job(s, running, status="running")
        failed = _pr(s, repo, 4)
        _job(s, failed, status="dead")
        never = _pr(s, repo, 5)
        s.commit()
        token = _key(s, "boss", "REPO_ADMIN")

        def ids(qs: str) -> list[int]:
            body = client.get(f"/api/v1/pull-requests?{qs}", headers=_h(token)).json()
            assert body["pagination"]["total"] == len(body["data"])
            return [p["id"] for p in body["data"]]

        assert ids("review=reviewed") == [clean.id, crit.id]
        assert ids("review=in_progress") == [running.id]
        assert ids("review=failed") == [failed.id]
        assert ids("review=not_reviewed") == [never.id]
        assert ids("severity=critical") == [crit.id]
        assert ids("severity=high") == []  # rejected findings do not count
        assert ids("severity=low") == []  # only the latest review counts
        assert ids("hasFindings=true") == [crit.id]
        assert set(ids("hasFindings=false")) == {clean.id, running.id, failed.id, never.id}
        assert ids("review=reviewed&hasFindings=false&perPage=1") == [clean.id]
        assert client.get("/api/v1/pull-requests?sort=bogus", headers=_h(token)).status_code in (
            400,
            422,
        )

        data = {
            p["id"]: p
            for p in client.get("/api/v1/pull-requests", headers=_h(token)).json()["data"]
        }
        assert data[crit.id]["reviewCount"] == 2
        assert data[crit.id]["latestReviewMode"] == "ai"
        assert data[crit.id]["firstSeenAt"] is not None
        assert data[crit.id]["lastReviewAt"] is not None
        assert data[clean.id]["latestReviewMode"] == "static_only_budget"
        assert data[never.id]["reviewCount"] == 0
        assert data[never.id]["firstSeenAt"] is None
        assert data[never.id]["latestReviewMode"] is None

    def test_detail_review_history(self, env) -> None:
        client, s = env
        pr = _pr(s, _repo(s, "o/a", 1), 1)
        first = _review(
            s,
            pr,
            at=utcnow_naive() - timedelta(hours=2),
            findings=[("high", "passed"), ("low", "rejected")],
            cost=0.25,
        )
        second = _review(s, pr, models=OVERSIZED_MODELS, events=[OVERSIZED_EVENT])
        s.commit()
        token = _key(s, "boss", "REPO_ADMIN")
        body = client.get(f"/api/v1/pull-requests/{pr.id}", headers=_h(token)).json()
        reviews = body["reviews"]
        assert [r["id"] for r in reviews] == [second.id, first.id]
        assert reviews[0]["mode"] == "static_only_oversized"
        assert reviews[0]["costUsd"] is None
        assert reviews[1]["mode"] == "ai" and reviews[1]["modeReason"] is None
        assert reviews[1]["findingCount"] == 1
        assert reviews[1]["bySeverity"] == {"high": 1}
        assert reviews[1]["costUsd"] == 0.25
        assert reviews[1]["commentPosted"] is True
        assert body["latestReview"]["mode"] == "static_only_oversized"
        assert "too large" in body["latestReview"]["modeReason"]


# --- overview -----------------------------------------------------------------------------


class TestOverview:
    def test_fields_and_period_math(self, env) -> None:
        client, s = env
        repo = _repo(s, "o/a", 1)
        today = day_start(utcnow_naive())
        start7 = today - timedelta(days=6)
        pr_in = _pr(s, repo, 1, "in window")
        _review(
            s,
            pr_in,
            at=start7,  # exactly window start 00:00: in
            findings=[("critical", "passed"), ("high", "passed"), ("low", "rejected")],
            cost=0.5,
        )
        pr_edge = _pr(s, repo, 2)
        _review(
            s,
            pr_edge,
            at=start7 - timedelta(seconds=1),  # 23:59:59 the day before: out of days=7
            findings=[("medium", "passed")],
            cost=0.25,
            models=BUDGET_MODELS,
        )
        pr_old = _pr(s, repo, 3)
        _review(s, pr_old, at=today - timedelta(days=20), models=SKIP_MODELS, status="skipped")
        pr_clean = _pr(s, repo, 4)
        _review(s, pr_clean, at=today + timedelta(hours=1))
        s.commit()
        token = _key(s, "boss", "REPO_ADMIN")

        week = client.get("/api/v1/stats/overview?days=7", headers=_h(token)).json()
        assert week["windowStartUtc"] == start7.date().isoformat()
        assert len(week["daily"]) == 7
        t = week["totals"]
        assert t["reviews"] == 2
        assert t["pullRequestsReviewed"] == 2
        assert t["findings"] == 2
        assert t["costUsd"] == 0.5
        assert t["cleanPullRequests"] == 1
        assert t["repositories"] == 1 and t["activeRepositories"] == 1
        assert t["pullRequests"] == 4
        assert t["openFindings"] == 3  # crit + high + medium (latest reviews, any time)
        assert week["reviewModes"]["ai"] == 2 and week["reviewModes"]["total"] == 2
        assert week["daily"][0]["reviews"] == 1
        assert week["daily"][0]["critical"] == 1 and week["daily"][0]["findings"] == 2
        assert week["daily"][0]["costUsd"] == 0.5
        assert week["findingsBySeverity"] == {"critical": 1, "high": 1}
        assert {c["category"] for c in week["findingsByCategory"]} == {"security", "correctness"}
        assert [n["severity"] for n in week["notableFindings"]] == ["high", "critical"]
        assert week["notableFindings"][0]["pullRequestTitle"] == "in window"
        # by finish time: the job queued at 23:59:59 the day before finished inside
        assert week["timeToReview"]["count"] == 3
        assert week["timeToReview"]["p50Minutes"] == 3.0
        assert week["topRepositories"][0]["fullName"] == "o/a"
        assert week["topRepositories"][0]["openFindings"] == 3
        assert week["spendTrackingSince"] == (start7 - timedelta(days=1)).date().isoformat()
        assert week["firstReviewAt"] == (today - timedelta(days=20)).date().isoformat()

        month = client.get("/api/v1/stats/overview?days=30", headers=_h(token)).json()
        assert month["totals"]["reviews"] == 4
        assert month["totals"]["findings"] == 3
        assert month["totals"]["costUsd"] == 0.75
        assert month["reviewModes"] == {
            "total": 4,
            "ai": 2,
            "staticOnlyBudget": 1,
            "staticOnlyOversized": 0,
            "staticOnlyOther": 0,
            "skipped": 1,
        }
        assert month["timeToReview"]["count"] == 3  # the skipped push is excluded
        assert client.get("/api/v1/stats/overview?days=0", headers=_h(token)).status_code in (
            400,
            422,
        )

    def test_tenant_isolation(self, env) -> None:
        client, s = env
        a, b = _repo(s, "o/a", 1), _repo(s, "o/b", 2)
        _review(s, _pr(s, a, 1), findings=[("high", "passed")], cost=0.1)
        _review(s, _pr(s, b, 1), findings=[("critical", "passed")], cost=9.0)
        s.commit()
        token = _key(s, "alice", "VIEWER", ["o/a"])
        body = client.get("/api/v1/stats/overview", headers=_h(token)).json()
        assert body["scope"] == "repositories"
        assert body["totals"]["repositories"] == 1
        assert body["totals"]["costUsd"] == 0.1
        assert body["findingsBySeverity"] == {"high": 1}
        assert {r["fullName"] for r in body["topRepositories"]} == {"o/a"}
        assert all(n["repository"] == "o/a" for n in body["notableFindings"])


# --- repositories ----------------------------------------------------------------------------


class TestRepositories:
    def test_sort_and_filter(self, env) -> None:
        client, s = env
        idle = _repo(s, "o/aaa-idle", 1)  # noqa: F841 - no PRs at all
        old = _repo(s, "o/bbb-old", 2)
        new = _repo(s, "o/ccc-new", 3)
        _review(s, _pr(s, old, 1), at=utcnow_naive() - timedelta(days=3))
        _review(
            s,
            _pr(s, new, 1),
            findings=[("high", "passed"), ("high", "passed"), ("low", "rejected")],
        )
        _review(s, _pr(s, new, 2), findings=[("critical", "passed")])
        s.commit()
        token = _key(s, "boss", "REPO_ADMIN")

        def names(qs: str) -> list[str]:
            body = client.get(f"/api/v1/repositories?{qs}", headers=_h(token)).json()
            assert body["pagination"]["total"] == len(body["data"])
            return [r["fullName"] for r in body["data"]]

        assert names("") == ["o/aaa-idle", "o/bbb-old", "o/ccc-new"]
        assert names("sort=activity") == ["o/ccc-new", "o/bbb-old", "o/aaa-idle"]
        assert names("withPullRequests=true") == ["o/bbb-old", "o/ccc-new"]
        row = client.get(f"/api/v1/repositories/{new.id}", headers=_h(token)).json()
        assert row["reviewCount"] == 2
        assert row["findingCount"] == 3
        assert row["openBySeverity"] == {"high": 2, "critical": 1}
        assert row["openFindingCount"] == 3
        assert row["lastReviewAt"] is not None


# --- audit -----------------------------------------------------------------------------------


def _event(
    s, action, *, actor="ido-worker", entity_type="pull_request", entity_id="0", job=None, at=None
):
    e = AuditEvent(
        actor=actor,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id),
        job_id=job.id if job is not None else None,
        payload={},
        occurred_at=at or utcnow_naive(),
    )
    s.add(e)
    s.flush()
    return e


class TestAudit:
    def _seed(self, s):
        a, b = _repo(s, "o/a", 1), _repo(s, "o/b", 2)
        pr_a, pr_b = _pr(s, a, 7, "Add login"), _pr(s, b, 9)
        review = _review(s, pr_a, findings=[("high", "passed")])
        finding = s.query(Finding).filter_by(review_id=review.id).one()
        today = day_start(utcnow_naive())
        ev = {
            "job": _event(
                s,
                "review_posted",
                entity_type="review_job",
                job=s.get(ReviewJob, review.review_job_id),
            ),
            "pr": _event(s, "pr_opened", entity_id=pr_a.id, at=today - timedelta(days=2)),
            "finding": _event(
                s,
                "finding_resolved",
                actor="user:alice",
                entity_type="finding",
                entity_id=finding.id,
            ),
            "review": _event(s, "review_stored", entity_type="review", entity_id=review.id),
            "other": _event(s, "pr_opened", entity_id=pr_b.id, at=today - timedelta(seconds=1)),
            "none": _event(s, "installation_created", entity_type="installation", entity_id=1),
        }
        s.commit()
        return a, b, pr_a, ev

    def test_filters_and_context(self, env) -> None:
        client, s = env
        a, b, pr_a, ev = self._seed(s)
        token = _key(s, "boss", "REPO_ADMIN")

        def get(qs: str) -> list[dict]:
            body = client.get(f"/api/v1/audit-events?{qs}", headers=_h(token)).json()
            assert body["pagination"]["total"] == len(body["data"])
            return body["data"]

        def ids(qs: str) -> set[int]:
            return {e["id"] for e in get(qs)}

        assert ids("action=pr_opened,finding_resolved") == {
            ev["pr"].id,
            ev["other"].id,
            ev["finding"].id,
        }
        assert ids("actorKind=person") == {ev["finding"].id}
        assert ev["finding"].id not in ids("actorKind=ido")
        assert ids(f"repositoryId={a.id}") == {ev[k].id for k in ("job", "pr", "finding", "review")}
        today = day_start(utcnow_naive()).date()
        yesterday = today - timedelta(days=1)
        assert ids(f"since={today}") == ids("") - {ev["pr"].id, ev["other"].id}
        assert ids(f"until={yesterday}") == {ev["pr"].id, ev["other"].id}
        assert ids(f"since={yesterday}&until={yesterday}") == {ev["other"].id}

        ctx = {e["id"]: e["context"] for e in get("")}
        for k in ("job", "pr", "finding", "review"):
            assert ctx[ev[k].id] == {
                "repositoryId": a.id,
                "repositoryFullName": "o/a",
                "pullRequestId": pr_a.id,
                "pullRequestNumber": 7,
                "pullRequestTitle": "Add login",
            }
        assert ctx[ev["other"].id]["repositoryFullName"] == "o/b"
        assert ctx[ev["none"].id] is None

        facets = client.get("/api/v1/audit-events/facets", headers=_h(token)).json()
        assert {"action": "pr_opened", "count": 2} in facets["actions"]
        assert {"actor": "user:alice", "count": 1} in facets["actors"]
        assert facets["firstAt"] is not None and facets["lastAt"] is not None
        scoped = client.get(
            f"/api/v1/audit-events/facets?repositoryId={b.id}", headers=_h(token)
        ).json()
        assert scoped["actions"] == [{"action": "pr_opened", "count": 1}]

    def test_tenant_isolation(self, env) -> None:
        client, s = env
        a, b, _, ev = self._seed(s)
        token = _key(s, "alice", "VIEWER", ["o/a"])
        assert client.get("/api/v1/audit-events", headers=_h(token)).status_code == 403
        assert client.get("/api/v1/audit-events/facets", headers=_h(token)).status_code == 403
        assert (
            client.get(f"/api/v1/audit-events?repositoryId={b.id}", headers=_h(token)).status_code
            == 404
        )
        body = client.get(f"/api/v1/audit-events?repositoryId={a.id}", headers=_h(token)).json()
        assert {e["id"] for e in body["data"]} == {
            ev[k].id for k in ("job", "pr", "finding", "review")
        }
        assert all(e["context"]["repositoryFullName"] == "o/a" for e in body["data"])
        facets = client.get(f"/api/v1/audit-events/facets?repositoryId={b.id}", headers=_h(token))
        assert facets.status_code == 404


# --- spend and acceptance additions -------------------------------------------------------------


class TestSpendAndAcceptance:
    def _seed(self, s):
        repo = _repo(s, "o/a", 1)
        today = day_start(utcnow_naive())
        start7 = today - timedelta(days=6)
        pr1, pr2 = _pr(s, repo, 1, "first"), _pr(s, repo, 2, "second")
        _review(s, pr1, at=start7, cost=0.5, findings=[("high", "passed"), ("low", "passed")])
        _review(s, pr1, at=start7 + timedelta(hours=1), models=BUDGET_MODELS)
        _review(
            s,
            pr2,
            at=start7 - timedelta(seconds=1),
            models=OVERSIZED_MODELS,
            events=[OVERSIZED_EVENT],
            findings=[("medium", "passed")],
        )
        _review(s, pr2, at=today - timedelta(days=20), cost=0.1, findings=[("low", "passed")])
        s.commit()
        return today, start7, pr1, pr2

    def test_spend_period_math_and_modes(self, env) -> None:
        client, s = env
        today, start7, *_ = self._seed(s)
        token = _key(s, "boss", "REPO_ADMIN")
        week = client.get("/api/v1/stats/spend?days=7", headers=_h(token)).json()
        assert week["daily"][0]["date"] == start7.date().isoformat()
        assert week["daily"][0]["allReviews"] == 2
        assert week["daily"][0]["staticOnlyReviews"] == 1
        assert week["daily"][0]["reviews"] == 1
        assert week["reviewModes"] == {
            "total": 2,
            "ai": 1,
            "staticOnlyBudget": 1,
            "staticOnlyOversized": 0,
            "staticOnlyOther": 0,
            "skipped": 0,
        }
        assert week["spendTrackingSince"] == (today - timedelta(days=20)).date().isoformat()
        assert week["firstReviewAt"] == (today - timedelta(days=20)).date().isoformat()
        month = client.get("/api/v1/stats/spend?days=30", headers=_h(token)).json()
        assert month["reviewModes"]["total"] == 4
        assert month["reviewModes"]["staticOnlyOversized"] == 1
        assert sum(d["allReviews"] for d in month["daily"]) == 4
        assert sum(d["staticOnlyReviews"] for d in month["daily"]) == 2

    def test_acceptance_daily_and_pull_requests(self, env) -> None:
        client, s = env
        today, start7, pr1, pr2 = self._seed(s)
        token = _key(s, "boss", "REPO_ADMIN")
        week = client.get("/api/v1/stats/acceptance?days=7", headers=_h(token)).json()
        assert [(d["date"], d["posted"]) for d in week["daily"]] == [(start7.date().isoformat(), 2)]
        assert [(p["pullRequestId"], p["posted"]) for p in week["pullRequests"]] == [(pr1.id, 2)]
        assert week["pullRequests"][0]["title"] == "first"
        assert week["pullRequests"][0]["repository"] == "o/a"
        assert week["pullRequests"][0]["number"] == 1
        assert week["pullRequests"][0]["open"] == 2
        assert week["pullRequests"][0]["lastPostedAt"] is not None
        assert week["firstPostedAt"] == (today - timedelta(days=20)).date().isoformat()
        month = client.get("/api/v1/stats/acceptance?days=30", headers=_h(token)).json()
        assert sum(d["posted"] for d in month["daily"]) == 4
        assert [(p["pullRequestId"], p["posted"]) for p in month["pullRequests"]] == [
            (pr1.id, 2),
            (pr2.id, 2),
        ]

    def test_tenant_isolation(self, env) -> None:
        client, s = env
        self._seed(s)
        b = _repo(s, "o/b", 2)
        _review(
            s,
            _pr(s, b, 1),
            cost=5.0,
            findings=[("high", "passed")],
            at=utcnow_naive() - timedelta(days=40),
        )
        s.commit()
        token = _key(s, "alice", "VIEWER", ["o/b"])
        spend = client.get("/api/v1/stats/spend?days=7", headers=_h(token)).json()
        assert spend["reviewModes"]["total"] == 0
        assert (
            spend["firstReviewAt"]
            == (day_start(utcnow_naive()) - timedelta(days=40)).date().isoformat()
        )
        acc = client.get("/api/v1/stats/acceptance?days=30", headers=_h(token)).json()
        assert acc["pullRequests"] == [] and acc["daily"] == []
        assert acc["firstPostedAt"] == spend["firstReviewAt"]

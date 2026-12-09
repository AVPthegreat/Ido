"""GET /api/v1/stats/trust: aggregation, period filter, empty data, tenant isolation."""

from __future__ import annotations

import uuid
from datetime import timedelta

from ido.api.v1.trust import skip_reason
from ido.db.models import AuditEvent, Finding, LlmSpend, Review, utcnow_naive
from ido.db.models_human import FindingState
from tests.integration.test_api_dashboard import _h, _job, _key, _pr, _repo, env  # noqa: F401

URL = "/api/v1/stats/trust"


def _posted(s, pr, *, at=None, findings=(), money=None, proof_meta=None, cost=None, delay=None):
    """A posted review. findings: dicts with severity, proof_status, reason, human,
    posted (inline comment), key. delay: minutes from enqueue to the review_posted event."""
    at = at or utcnow_naive()
    job = _job(s, pr, at=at)
    models: dict = {"pipeline": "multi"}
    if money is not None:
        models["money_risk"] = {"level": money}
    if proof_meta is not None:
        models["proof"] = proof_meta
    review = Review(
        review_job_id=job.id,
        pull_request_id=pr.id,
        commit_sha=uuid.uuid4().hex,
        models=models,
        status="posted",
        created_at=at,
        comment_id=99,
    )
    s.add(review)
    s.flush()
    for f in findings:
        row = Finding(
            review_id=review.id,
            external_key=f.get("key") or f"F-{uuid.uuid4().hex[:8]}",
            category="logic",
            severity=f["severity"],
            file_path="a.py",
            line_start=1,
            line_end=1,
            title="t",
            gate_status="passed",
            comment_id=99 if f.get("posted", True) else None,
            proof_status=f.get("proof_status"),
            proof={"status": f["proof_status"], "reason": f.get("reason", "")}
            if f.get("proof_status")
            else None,
            created_at=at,
        )
        s.add(row)
        s.flush()
        if f.get("human"):
            s.add(FindingState(finding_id=row.id, status=f["human"]))
    if cost is not None:
        s.add(
            LlmSpend(created_at=at, review_job_id=job.id, role="reviewer", model="m", cost_usd=cost)
        )
    if delay is not None:
        s.add(
            AuditEvent(
                actor="ido-worker",
                action="review_posted",
                entity_type="review",
                entity_id=str(review.id),
                job_id=job.id,
                payload={},
                occurred_at=at + timedelta(minutes=delay),
            )
        )
    s.flush()
    return review


def _admin(s) -> str:
    return _key(s, "root", "REPO_ADMIN")


def test_skip_reason_groups_the_proof_stage_reasons() -> None:
    assert skip_reason("sandbox unavailable: docker not found") == "sandbox_unavailable"
    assert skip_reason("per-review cap of 3 proof attempt(s)") == "budget"
    assert skip_reason("per-review proof cost cap reached") == "budget"
    assert skip_reason("cost cap: projected $0.2 > cap") == "budget"
    assert skip_reason("no proof runner for .go") == "no_runner"
    assert skip_reason("") == "other"
    assert skip_reason(None) == "other"


def test_empty_data(env) -> None:  # noqa: F811
    client, s = env
    token = _admin(s)
    body = client.get(URL, headers=_h(token)).json()
    assert body["days"] == 30 and body["scope"] == "all"
    assert body["findings"]["posted"] == 0
    proof = body["findings"]["proof"]
    assert proof["serious"] == 0 and proof["precision"] is None
    assert body["silence"]["reviewedPullRequests"] == 0
    assert body["silence"]["silentShare"] is None
    assert body["cost"]["medianUsd"] is None and body["cost"]["totalUsd"] == 0
    ttfc = body["cost"]["timeToFirstComment"]
    assert ttfc == {"count": 0, "p50Minutes": None, "p90Minutes": None}
    assert body["moneyGuard"]["byLevel"] == {"high": 0, "incomplete": 0, "low": 0, "none": 0}


def test_aggregation(env) -> None:  # noqa: F811
    client, s = env
    repo = _repo(s, "o/a", 1)
    pr1, pr2, pr3 = _pr(s, repo, 1), _pr(s, repo, 2), _pr(s, repo, 3)
    now = utcnow_naive()
    _posted(
        s,
        pr1,
        at=now - timedelta(hours=3),
        findings=[
            {"severity": "high", "proof_status": "proven", "human": "RESOLVED"},
            {"severity": "critical", "proof_status": "proven", "human": "FALSE_POSITIVE"},
            {"severity": "high", "proof_status": "proven"},
            {"severity": "critical", "proof_status": "not_proven"},
            {"severity": "high", "proof_status": "error", "reason": "sandbox: boom"},
            {"severity": "high", "proof_status": "skipped", "reason": "sandbox unavailable: x"},
            {"severity": "high", "proof_status": "skipped", "reason": "per-review cap of 3"},
            {"severity": "high", "key": "F-stopped"},
            {"severity": "high"},
            {"severity": "medium"},
            {"severity": "high", "posted": False},  # stored, never posted: not counted
        ],
        proof_meta={"enabled": True, "budget_stopped_keys": ["F-stopped"]},
        money="high",
        cost=0.02,
        delay=2,
    )
    # pr2: clean, a "nothing found" review, twice (a second push)
    _posted(s, pr2, at=now - timedelta(hours=2), money="low", cost=0.01, delay=4)
    _posted(s, pr2, at=now - timedelta(hours=1), money="none", cost=0.03, delay=1)
    # pr3: guard did not run (no money_risk), clean
    _posted(s, pr3, at=now - timedelta(minutes=30), cost=0.05, delay=10)
    s.commit()
    body = client.get(URL, headers=_h(_admin(s))).json()

    f = body["findings"]
    assert f["posted"] == 10
    assert f["bySeverity"] == {"high": 7, "critical": 2, "medium": 1}
    p = f["proof"]
    assert (p["serious"], p["proven"], p["notProven"], p["error"], p["skipped"]) == (9, 3, 1, 1, 2)
    assert p["timeBudgetStopped"] == 1 and p["notAttempted"] == 1
    assert p["skippedByReason"] == {"sandboxUnavailable": 1, "budget": 1, "noRunner": 0, "other": 0}
    assert p["humanVerdicts"] == {"accepted": 1, "dismissed": 0, "rejected": 1, "decided": 2}
    assert p["precision"] == 0.5

    sil = body["silence"]
    assert sil["reviewedPullRequests"] == 3 and sil["silentPullRequests"] == 2
    assert sil["silentShare"] == round(2 / 3, 4)
    assert sil["postedReviews"] == 4 and sil["nothingFoundReviews"] == 3

    c = body["cost"]
    assert c["aiReviews"] == 4 and c["totalUsd"] == 0.11 and c["medianUsd"] == 0.025
    # first posted review per PR: pr1 2 min, pr2 4 min (not the later 1 min), pr3 10 min
    assert c["timeToFirstComment"] == {"count": 3, "p50Minutes": 4.0, "p90Minutes": 8.8}

    mg = body["moneyGuard"]
    assert mg["checkedPullRequests"] == 2  # pr2's latest review is "none"; pr3 not checked
    assert mg["byLevel"] == {"high": 1, "incomplete": 0, "low": 0, "none": 1}


def test_period_filter(env) -> None:  # noqa: F811
    client, s = env
    repo = _repo(s, "o/a", 1)
    old, new = _pr(s, repo, 1), _pr(s, repo, 2)
    now = utcnow_naive()
    _posted(
        s,
        old,
        at=now - timedelta(days=40),
        findings=[{"severity": "high", "proof_status": "proven"}],
        money="high",
        cost=1.0,
        delay=5,
    )
    # the same PR posts again in the window: its FIRST comment is still 40 days ago
    _posted(s, old, at=now - timedelta(days=1), delay=1)
    _posted(s, new, at=now - timedelta(days=2), cost=0.5, delay=3)
    s.commit()
    token = _admin(s)
    month = client.get(URL, params={"days": 30}, headers=_h(token)).json()
    assert month["findings"]["posted"] == 0
    assert month["silence"]["reviewedPullRequests"] == 2
    assert month["cost"]["totalUsd"] == 0.5
    assert month["cost"]["timeToFirstComment"]["count"] == 1
    assert month["moneyGuard"]["checkedPullRequests"] == 0
    quarter = client.get(URL, params={"days": 90}, headers=_h(token)).json()
    assert quarter["findings"]["proof"]["proven"] == 1
    assert quarter["cost"]["totalUsd"] == 1.5
    assert quarter["cost"]["timeToFirstComment"]["count"] == 2
    # the old PR's latest review WITH a level (the later one has none) is 40 days ago
    assert quarter["moneyGuard"]["byLevel"]["high"] == 1
    for bad in (0, 366):
        assert client.get(URL, params={"days": bad}, headers=_h(token)).status_code in (400, 422)


def test_tenant_isolation(env) -> None:  # noqa: F811
    client, s = env
    a, b = _repo(s, "o/a", 1), _repo(s, "o/b", 2)
    _posted(
        s,
        _pr(s, a, 1),
        findings=[{"severity": "high", "proof_status": "proven", "human": "RESOLVED"}],
        money="low",
        cost=0.1,
        delay=2,
    )
    _posted(
        s,
        _pr(s, b, 1),
        findings=[
            {"severity": "critical", "proof_status": "proven", "human": "FALSE_POSITIVE"},
            {"severity": "high", "proof_status": "skipped", "reason": "sandbox unavailable: x"},
        ],
        money="high",
        cost=9.0,
        delay=30,
    )
    _posted(s, _pr(s, b, 2), cost=5.0, delay=50)
    s.commit()
    token = _key(s, "alice", "VIEWER", ["o/a"])
    body = client.get(URL, headers=_h(token)).json()
    assert body["scope"] == "repositories"
    assert body["findings"]["posted"] == 1
    assert body["findings"]["bySeverity"] == {"high": 1}
    assert body["findings"]["proof"]["skipped"] == 0
    assert body["findings"]["proof"]["precision"] == 1.0
    assert body["silence"]["reviewedPullRequests"] == 1
    assert body["silence"]["silentPullRequests"] == 0
    assert body["cost"]["totalUsd"] == 0.1 and body["cost"]["aiReviews"] == 1
    assert body["cost"]["timeToFirstComment"]["count"] == 1
    assert body["cost"]["timeToFirstComment"]["p50Minutes"] == 2.0
    assert body["moneyGuard"]["byLevel"] == {"high": 0, "incomplete": 0, "low": 1, "none": 0}
    # a key for a repository with no rows sees nothing at all
    nobody = _key(s, "bob", "VIEWER", ["o/none"])
    empty = client.get(URL, headers=_h(nobody)).json()
    assert empty["findings"]["posted"] == 0 and empty["cost"]["totalUsd"] == 0
    assert empty["silence"]["postedReviews"] == 0
    # no key: refused
    assert client.get(URL).status_code == 401

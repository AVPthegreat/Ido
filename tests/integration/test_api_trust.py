"""GET /api/v1/stats/trust: aggregation, period filter, empty data, tenant isolation,
narrow JSON reads, bounded time-to-first-comment, the trust_0001 index."""

from __future__ import annotations

import importlib.util
import re
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import event, text

from ido.api.v1.trust import skip_reason
from ido.db.models import AuditEvent, Finding, LlmSpend, Review, ReviewJob, utcnow_naive
from ido.db.models_human import FindingState
from tests.integration.test_api_dashboard import _h, _job, _key, _pr, _repo, env  # noqa: F401

URL = "/api/v1/stats/trust"


def _posted(
    s,
    pr,
    *,
    at=None,
    findings=(),
    money=None,
    proof_meta=None,
    cost=None,
    delay=None,
    degraded=None,
):
    """A posted review. findings: dicts with severity, proof_status, reason, human,
    posted (inline comment), key. delay: minutes from enqueue to the review_posted event."""
    at = at or utcnow_naive()
    job = _job(s, pr, at=at)
    models: dict = {"pipeline": "multi"}
    if money is not None:
        models["money_risk"] = {"level": money}
    if proof_meta is not None:
        models["proof"] = proof_meta
    if degraded is not None:
        models["degraded"] = degraded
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
            gate_status=f.get("gate", "passed"),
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
    assert body["moneyGuard"]["byLevel"] == {
        "high": 0,
        "incomplete": 0,
        "low": 0,
        "none": 0,
        "other": 0,
    }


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
    assert mg["byLevel"] == {"high": 1, "incomplete": 0, "low": 0, "none": 1, "other": 0}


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
    assert body["moneyGuard"]["byLevel"] == {
        "high": 0,
        "incomplete": 0,
        "low": 1,
        "none": 0,
        "other": 0,
    }
    # a key for a repository with no rows sees nothing at all
    nobody = _key(s, "bob", "VIEWER", ["o/none"])
    empty = client.get(URL, headers=_h(nobody)).json()
    assert empty["findings"]["posted"] == 0 and empty["cost"]["totalUsd"] == 0
    assert empty["silence"]["postedReviews"] == 0
    # no key: refused
    assert client.get(URL).status_code == 401


def test_nothing_found_means_no_finding_passed_the_gate(env) -> None:  # noqa: F811
    client, s = env
    repo = _repo(s, "o/a", 1)
    now = utcnow_naive()
    # a finding that passed the gate but was listed in the summary only (no inline
    # comment): the PR is silent, but the review did find something
    _posted(s, _pr(s, repo, 1), at=now, findings=[{"severity": "low", "posted": False}])
    # only a gate-rejected / verifier-uncertain finding: nothing found
    _posted(
        s,
        _pr(s, repo, 2),
        at=now,
        findings=[
            {"severity": "high", "posted": False, "gate": "rejected"},
            {"severity": "high", "posted": False, "gate": "uncertain"},
        ],
    )
    _posted(s, _pr(s, repo, 3), at=now)  # no findings at all: nothing found
    s.commit()
    sil = client.get(URL, headers=_h(_admin(s))).json()["silence"]
    assert sil["postedReviews"] == 3
    assert sil["silentPullRequests"] == 3  # no inline comment anywhere
    assert sil["nothingFoundReviews"] == 2  # not 3: the summary-only finding counts


def test_degraded_review_is_incomplete_not_nothing_found_or_silent(env) -> None:  # noqa: F811
    client, s = env
    repo = _repo(s, "o/a", 1)
    now = utcnow_naive()
    _posted(s, _pr(s, repo, 1), at=now)  # complete, nothing found, silent
    _posted(s, _pr(s, repo, 2), at=now, degraded="partial")  # no findings: incomplete
    _posted(s, _pr(s, repo, 3), at=now, degraded="static_only")
    # degraded with a passed summary-only finding: still incomplete, never "found" twice
    _posted(
        s,
        _pr(s, repo, 4),
        at=now,
        degraded="partial",
        findings=[{"severity": "low", "posted": False}],
    )
    s.commit()
    sil = client.get(URL, headers=_h(_admin(s))).json()["silence"]
    assert sil["postedReviews"] == 4
    assert sil["incompleteReviews"] == 3
    assert sil["nothingFoundReviews"] == 1  # only the complete one
    assert sil["reviewedPullRequests"] == 1  # degraded-only PRs are not in the silence count
    assert sil["silentPullRequests"] == 1
    assert sil["silentShare"] == 1.0


def test_unknown_money_level_is_other(env) -> None:  # noqa: F811
    client, s = env
    repo = _repo(s, "o/a", 1)
    now = utcnow_naive()
    _posted(s, _pr(s, repo, 1), at=now, money="critical")  # not a level this page knows
    _posted(s, _pr(s, repo, 2), at=now, money="low")
    s.commit()
    mg = client.get(URL, headers=_h(_admin(s))).json()["moneyGuard"]
    assert mg["checkedPullRequests"] == 2
    assert mg["byLevel"] == {"high": 0, "incomplete": 0, "low": 1, "none": 0, "other": 1}


def test_reads_only_the_json_fields_it_uses(env) -> None:  # noqa: F811
    client, s = env
    repo = _repo(s, "o/a", 1)
    _posted(
        s,
        _pr(s, repo, 1),
        findings=[{"severity": "high", "key": "F-stop"}],
        proof_meta={"enabled": True, "budget_stopped_keys": ["F-stop"], "big": "x" * 5000},
        money="incomplete",
        degraded="partial",
    )
    s.commit()
    statements: list[str] = []

    def grab(_conn, _cursor, statement, *_a) -> None:  # noqa: ANN001
        statements.append(statement)

    engine = s.get_bind()
    event.listen(engine, "before_cursor_execute", grab)
    try:
        body = client.get(URL, headers=_h(_admin(s))).json()
    finally:
        event.remove(engine, "before_cursor_execute", grab)
    assert body["findings"]["proof"]["timeBudgetStopped"] == 1
    assert body["moneyGuard"]["byLevel"]["incomplete"] == 1
    assert body["silence"]["incompleteReviews"] == 1
    trust_sql = [x for x in statements if "reviews" in x and "pull_requests" in x]
    assert trust_sql
    for sql in trust_sql:
        # every use of reviews.models is a JSON path extraction, never the whole blob
        rest = re.sub(r"reviews\.models\s*(#>>?|,\s*(\?|%\(|'))", "", sql)
        assert "reviews.models" not in rest, sql


def test_time_to_first_comment_is_bounded_to_prs_reviewed_in_the_window(env) -> None:  # noqa: F811
    client, s = env
    repo = _repo(s, "o/a", 1)
    now = utcnow_naive()
    _posted(s, _pr(s, repo, 1), at=now - timedelta(hours=1), delay=6)
    # a review_posted event for a PR whose review is not a posted one in the window
    # (draft row): not read, even though the event itself is recent
    other = _pr(s, repo, 2)
    job = _job(s, other, at=now - timedelta(hours=2))
    s.add(
        Review(
            review_job_id=job.id,
            pull_request_id=other.id,
            commit_sha="b" * 40,
            models={},
            status="draft",
            created_at=now - timedelta(hours=2),
        )
    )
    s.add(
        AuditEvent(
            actor="ido-worker",
            action="review_posted",
            entity_type="review",
            entity_id="x",
            job_id=job.id,
            payload={},
            occurred_at=now - timedelta(hours=1),
        )
    )
    # a PR reviewed in the window that had two jobs posting at the same second:
    # still one value
    pr3 = _pr(s, repo, 3)
    _posted(s, pr3, at=now - timedelta(hours=3), delay=30)
    twin = _job(s, pr3, at=now - timedelta(hours=3))
    s.add(
        AuditEvent(
            actor="ido-worker",
            action="review_posted",
            entity_type="review",
            entity_id="y",
            job_id=twin.id,
            payload={},
            occurred_at=now - timedelta(hours=3) + timedelta(minutes=30),
        )
    )
    s.commit()
    ttfc = client.get(URL, headers=_h(_admin(s))).json()["cost"]["timeToFirstComment"]
    assert ttfc["count"] == 2
    assert ttfc["p50Minutes"] == 18.0  # 6 and 30
    assert s.query(ReviewJob).count() == 4


def test_student_key_gets_zeros_for_its_own_only_repositories(env) -> None:  # noqa: F811
    from ido.api.v1.auth import create_api_key, create_user
    from ido.db.models_billing import Tenant, TenantMember

    client, s = env
    repo = _repo(s, "uni/cs101", 1)
    _posted(
        s,
        _pr(s, repo, 1),
        findings=[{"severity": "high", "proof_status": "proven", "human": "RESOLVED"}],
        money="high",
        cost=0.4,
        delay=3,
    )
    tenant = Tenant(installation_id=repo.installation_id, name="uni")
    s.add(tenant)
    s.flush()
    user = create_user(s, "alice", "VIEWER", [])  # self-serve: repos come from teams
    s.add(TenantMember(tenant_id=tenant.id, user_id=user.id, role="student"))
    s.commit()
    _, token = create_api_key(s, user)
    s.commit()
    body = client.get(URL, headers=_h(token)).json()
    assert body["scope"] == "repositories"
    assert body["findings"]["posted"] == 0
    assert body["findings"]["proof"]["serious"] == 0
    assert body["silence"]["postedReviews"] == 0
    assert body["silence"]["reviewedPullRequests"] == 0
    assert body["cost"]["totalUsd"] == 0 and body["cost"]["aiReviews"] == 0
    assert body["cost"]["timeToFirstComment"]["count"] == 0
    assert body["moneyGuard"]["checkedPullRequests"] == 0
    # the same team as a full member sees the class numbers
    s.query(TenantMember).filter_by(user_id=user.id).update({"role": "member"})
    s.commit()
    full = client.get(URL, headers=_h(token)).json()
    assert full["findings"]["posted"] == 1 and full["cost"]["totalUsd"] == 0.4


ROOT = Path(__file__).resolve().parents[2]


def _trust_migration():  # noqa: ANN202
    path = ROOT / "alembic" / "versions" / "trust_0001_reviews_status_created_index.py"
    spec = importlib.util.spec_from_file_location("trust_0001", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_trust_index_migration_upgrade_and_downgrade(db_session) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from ido.db.session import get_engine

    module = _trust_migration()
    assert module.down_revision == "proof_0003"

    def run(step: str) -> None:
        with get_engine().connect() as conn:
            with Operations.context(MigrationContext.configure(conn)):
                getattr(module, step)()
            conn.commit()

    def names() -> set[str]:
        db_session.commit()
        if db_session.get_bind().dialect.name == "postgresql":
            sql = "SELECT indexname FROM pg_indexes WHERE tablename = 'reviews'"
        else:
            sql = "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'reviews'"
        return {str(r[0]) for r in db_session.execute(text(sql))}

    run("downgrade")  # the test schema comes from the models, which carry the index
    assert module.INDEX not in names()
    run("upgrade")
    run("upgrade")  # idempotent (IF NOT EXISTS)
    assert module.INDEX in names()
    run("downgrade")
    assert module.INDEX not in names()

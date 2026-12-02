"""Acceptance tracking end to end: pushes (fixed), closed/reopened webhooks
(ignored), the human workflow (accepted/dismissed/rejected) and
GET /api/v1/stats/acceptance with tenant scoping. No model or network calls:
the LLM and GitHub are fakes, and outcome tracking never calls the LLM."""

from __future__ import annotations

import json
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from ido.db.models import (
    AuditEvent,
    Finding,
    Installation,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
    utcnow_naive,
)
from ido.db.models_human import FindingState, Resolution
from ido.db.models_outcomes import FindingOutcome
from ido.github.client import GitHubError
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from ido.llm.router import ModelRouter
from ido.outcomes import observe_after_review, on_pull_request_state
from tests.integration.test_pipeline_flow import FILES, PULL
from tests.integration.test_repeat_findings import (
    SAME_CLAIM,
    SHA_2,
    _first_push,
    _push,
    _response,
)

SHA_1 = PULL["head"]["sha"]
SHA_3 = "ccc333ddd444eee555fff666aaa111bbb222ccc3"
PATH = "src/retry.py"

V1 = """MAX_RETRIES = 3
# helper below
def run(task):
    for i in range(0, MAX_RETRIES + 1):
        try:
            return task()
        except Exception:
            continue
"""
V2_FIXED = V1.replace("range(0, MAX_RETRIES + 1)", "range(0, MAX_RETRIES)")
V2_MOVED = "import time\n# retry helper module\n" + V1


class CountingGitHub(FakeGitHubClient):
    """FakeGitHubClient that can also fail reads with a chosen status."""

    def __init__(self, *, fail: dict[str, int] | None = None, **kw) -> None:
        super().__init__(**kw)
        self._fail = fail or {}

    def get_file_contents(self, repo_full_name: str, path: str, ref: str = "") -> str:
        status = self._fail.get(f"{path}@{ref}")
        if status:
            self.calls.append({"op": "get_file_contents", "path": path, "ref": ref})
            raise GitHubError(status, "boom")
        return super().get_file_contents(repo_full_name, path, ref)


def _gh(contents: dict[str, str], **kw) -> CountingGitHub:
    return CountingGitHub(file_contents=contents, **kw)


def _observe(db, pr, sha: str, gh, job_id=None):
    repo = db.get(Repository, pr.repository_id)
    if job_id is None:
        job_id = db.scalar(
            select(ReviewJob.id).where(ReviewJob.commit_sha == sha).order_by(ReviewJob.id)
        )
    out = observe_after_review(
        db, gh, job_id=job_id, commit_sha=sha, pull_request=pr, repository=repo
    )
    db.commit()
    return out


def _outcome(db, finding_id: int) -> FindingOutcome | None:
    db.expire_all()
    return db.get(FindingOutcome, finding_id)


def _first(db):
    """Push 1: one finding posted on SHA_1, flagged lines captured."""
    pr, first = _first_push(db)
    _observe(db, pr, SHA_1, _gh({f"{PATH}@{SHA_1}": V1}))
    row = _outcome(db, first.id)
    assert row is not None and row.outcome == "open"
    assert row.anchor_text == "defrun(task):foriinrange(0MAX_RETRIES+1):"
    return pr, first


def _new_job(db, pr, sha: str, *, status: str = "posted", models: dict | None = None):
    """A review job for a new push whose review ran (posted) unless told otherwise."""
    job = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha=sha)
    db.add(job)
    db.flush()
    db.add(
        Review(
            review_job_id=job.id,
            pull_request_id=pr.id,
            commit_sha=sha,
            status=status,
            models=models or {},
            comment_id=None,
        )
    )
    db.commit()
    return job


class TestFixedOnPush:
    def test_changed_lines_mark_fixed(self, db_session) -> None:
        pr, first = _first(db_session)
        job = _new_job(db_session, pr, SHA_2)
        counts = _observe(db_session, pr, SHA_2, _gh({f"{PATH}@{SHA_2}": V2_FIXED}), job.id)
        row = _outcome(db_session, first.id)
        assert row.outcome == "fixed"
        assert row.observed_sha == SHA_2
        assert "changed" in row.reason
        assert counts["fixed"] == 1
        actions = [a.action for a in db_session.scalars(select(AuditEvent))]
        assert "outcomes_observed" in actions

    def test_moved_lines_stay_open(self, db_session) -> None:
        pr, first = _first(db_session)
        job = _new_job(db_session, pr, SHA_2)
        _observe(db_session, pr, SHA_2, _gh({f"{PATH}@{SHA_2}": V2_MOVED}), job.id)
        assert _outcome(db_session, first.id).outcome == "open"

    def test_reported_again_is_not_fixed_even_if_lines_changed(self, db_session) -> None:
        pr, first = _first(db_session)
        # push 2: the review reports the same claim again (repeat_of_open)
        _push(db_session, pr, sha=SHA_2, files=FILES, llm=FakeLLM([_response(SAME_CLAIM)]))
        _observe(db_session, pr, SHA_2, _gh({f"{PATH}@{SHA_2}": V2_FIXED}))
        row = _outcome(db_session, first.id)
        assert row.outcome == "open"

    def test_fixed_then_code_back_reopens(self, db_session) -> None:
        pr, first = _first(db_session)
        job2 = _new_job(db_session, pr, SHA_2)
        _observe(db_session, pr, SHA_2, _gh({f"{PATH}@{SHA_2}": V2_FIXED}), job2.id)
        assert _outcome(db_session, first.id).outcome == "fixed"
        # push 3 (e.g. a force push back to the old code)
        job3 = _new_job(db_session, pr, SHA_3)
        _observe(db_session, pr, SHA_3, _gh({f"{PATH}@{SHA_3}": V1}), job3.id)
        row = _outcome(db_session, first.id)
        assert row.outcome == "open"
        assert "still present" in row.reason

    def test_force_push_judged_on_the_new_commit_only(self, db_session) -> None:
        pr, first = _first(db_session)
        # a rewritten history whose new head still has the flagged lines
        job = _new_job(db_session, pr, SHA_3)
        rewritten = "# squashed\n" + V1 + "\n# more\n"
        gh = _gh({f"{PATH}@{SHA_3}": rewritten})
        _observe(db_session, pr, SHA_3, gh, job.id)
        assert _outcome(db_session, first.id).outcome == "open"
        refs = {c.get("ref") for c in gh.calls if c["op"] == "get_file_contents"}
        assert refs == {SHA_3}  # read by commit SHA, never by branch name

    def test_deleted_file_is_fixed_when_compare_says_removed(self, db_session) -> None:
        pr, first = _first(db_session)
        job = _new_job(db_session, pr, SHA_2)
        gh = _gh(
            {},
            compares={f"{SHA_1}...{SHA_2}": {"files": [{"filename": PATH, "status": "removed"}]}},
        )
        _observe(db_session, pr, SHA_2, gh, job.id)
        row = _outcome(db_session, first.id)
        assert row.outcome == "fixed" and "removed" in row.reason

    @pytest.mark.parametrize(
        "compares",
        [
            {},  # the compare call fails (404 / network): unknown
            # added and then renamed inside the PR: not listed by name as removed
            {f"{SHA_1}...{SHA_2}": {"files": [{"filename": "src/other.py", "status": "added"}]}},
            # a PR too large for the compare listing: the file is simply not listed
            {f"{SHA_1}...{SHA_2}": {"files": []}},
            # listed, but not as removed
            {f"{SHA_1}...{SHA_2}": {"files": [{"filename": PATH, "status": "modified"}]}},
        ],
    )
    def test_missing_file_without_proof_of_removal_is_unknown(self, db_session, compares) -> None:
        pr, first = _first(db_session)
        job = _new_job(db_session, pr, SHA_2)
        counts = _observe(db_session, pr, SHA_2, _gh({}, compares=compares), job.id)
        assert counts["unknown"] == 1
        assert _outcome(db_session, first.id).outcome == "open"

    def test_renamed_file_is_followed(self, db_session) -> None:
        pr, first = _first(db_session)
        job = _new_job(db_session, pr, SHA_2)
        renamed = {
            "filename": "src/retry_helper.py",
            "status": "renamed",
            "previous_filename": PATH,
        }
        gh = _gh(
            {f"src/retry_helper.py@{SHA_2}": V1},
            compares={f"{SHA_1}...{SHA_2}": {"files": [renamed]}},
        )
        _observe(db_session, pr, SHA_2, gh, job.id)
        assert _outcome(db_session, first.id).outcome == "open"
        # and a renamed file whose flagged code changed is fixed
        job3 = _new_job(db_session, pr, SHA_3)
        gh3 = _gh(
            {f"src/retry_helper.py@{SHA_3}": V2_FIXED},
            compares={f"{SHA_1}...{SHA_3}": {"files": [renamed]}},
        )
        _observe(db_session, pr, SHA_3, gh3, job3.id)
        row = _outcome(db_session, first.id)
        assert row.outcome == "fixed" and row.detail["path"] == "src/retry_helper.py"

    def test_whole_file_reformat_is_not_a_fix(self, db_session) -> None:
        pr, first = _first(db_session)
        job = _new_job(db_session, pr, SHA_2)
        reformatted = (
            "MAX_RETRIES = 3\n\n\n# helper below\ndef run(\n    task,\n):  # entry\n"
            "    # loop over attempts\n    for i in range(\n        0,\n        MAX_RETRIES + 1,\n"
            "    ):\n        try:\n            return task()\n        except Exception:\n"
            "            continue\n"
        )
        _observe(db_session, pr, SHA_2, _gh({f"{PATH}@{SHA_2}": reformatted}), job.id)
        assert _outcome(db_session, first.id).outcome == "open"

    @pytest.mark.parametrize(
        ("status", "models"),
        [
            ("skipped", {}),  # .ido.yml disabled, duplicate, pause
            ("failed", {}),
            ("posted", {"degraded": "static_only"}),  # agents never ran
            ("posted", {"degraded": "partial"}),
        ],
    )
    def test_push_whose_review_did_not_fully_run_judges_nothing(
        self, db_session, status, models
    ) -> None:
        pr, first = _first(db_session)
        job = _new_job(db_session, pr, SHA_2, status=status, models=models)
        gh = _gh({f"{PATH}@{SHA_2}": V2_FIXED})
        _observe(db_session, pr, SHA_2, gh, job.id)
        assert _outcome(db_session, first.id).outcome == "open"
        assert not [c for c in gh.calls if c.get("ref") == SHA_2]

    def test_job_with_no_review_at_all_judges_nothing(self, db_session) -> None:
        pr, first = _first(db_session)
        job = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha=SHA_2)
        db_session.add(job)
        db_session.commit()
        counts = _observe(db_session, pr, SHA_2, _gh({f"{PATH}@{SHA_2}": V2_FIXED}), job.id)
        assert counts["skipped"] == 1
        assert _outcome(db_session, first.id).outcome == "open"

    def test_compare_calls_count_against_the_budget(self, db_session, monkeypatch) -> None:
        import ido.outcomes as outcomes

        pr, first = _first(db_session)
        job = _new_job(db_session, pr, SHA_2)
        monkeypatch.setattr(outcomes, "MAX_FETCHES", 1)  # the 404 read uses it all
        gh = _gh(
            {},
            compares={f"{SHA_1}...{SHA_2}": {"files": [{"filename": PATH, "status": "removed"}]}},
        )
        counts = _observe(db_session, pr, SHA_2, gh, job.id)
        assert counts["unknown"] == 1
        assert not [c for c in gh.calls if c["op"] in ("compare_commits", "get_pull_files")]
        assert _outcome(db_session, first.id).outcome == "open"

    def test_stale_pr_state_never_reopens_on_a_closed_pr(self, db_session) -> None:
        """The close webhook lands after the job loaded the PR: the "back"
        step re-reads the state, so a reverted fix becomes ignored, not open."""
        pr, first = _first(db_session)
        job2 = _new_job(db_session, pr, SHA_2)
        _observe(db_session, pr, SHA_2, _gh({f"{PATH}@{SHA_2}": V2_FIXED}), job2.id)
        job3 = _new_job(db_session, pr, SHA_3)
        db_session.execute(
            PullRequest.__table__.update().where(PullRequest.id == pr.id).values(state="closed")
        )
        db_session.commit()
        from sqlalchemy.orm.attributes import set_committed_value

        set_committed_value(pr, "state", "open")  # the job's stale in-memory copy
        _observe(db_session, pr, SHA_3, _gh({f"{PATH}@{SHA_3}": V1}), job3.id)
        assert _outcome(db_session, first.id).outcome == "ignored"

    def test_unreadable_file_changes_nothing(self, db_session) -> None:
        pr, first = _first(db_session)
        job = _new_job(db_session, pr, SHA_2)
        counts = _observe(db_session, pr, SHA_2, _gh({}, fail={f"{PATH}@{SHA_2}": 502}), job.id)
        assert counts["unknown"] == 1
        assert _outcome(db_session, first.id).outcome == "open"

    def test_empty_content_is_unknown_not_fixed(self, db_session) -> None:
        # the contents API answers with no content for very large files
        pr, first = _first(db_session)
        job = _new_job(db_session, pr, SHA_2)
        _observe(db_session, pr, SHA_2, _gh({f"{PATH}@{SHA_2}": ""}), job.id)
        assert _outcome(db_session, first.id).outcome == "open"

    def test_untrackable_lines_are_never_fixed(self, db_session) -> None:
        pr, first = _first_push(db_session)
        # at the commit it was posted on, the flagged lines are trivial
        _observe(db_session, pr, SHA_1, _gh({f"{PATH}@{SHA_1}": "\n\n}\n)\n"}))
        assert _outcome(db_session, first.id).anchor_text == ""
        job = _new_job(db_session, pr, SHA_2)
        _observe(db_session, pr, SHA_2, _gh({f"{PATH}@{SHA_2}": "x = 1\n"}), job.id)
        assert _outcome(db_session, first.id).outcome == "open"

    def test_finding_from_before_tracking_is_captured_late(self, db_session) -> None:
        # no observation after push 1 (e.g. posted before this release)
        pr, first = _first_push(db_session)
        assert _outcome(db_session, first.id) is None
        job = _new_job(db_session, pr, SHA_2)
        gh = _gh({f"{PATH}@{SHA_1}": V1, f"{PATH}@{SHA_2}": V2_FIXED})
        _observe(db_session, pr, SHA_2, gh, job.id)
        assert _outcome(db_session, first.id).outcome == "fixed"

    def test_wired_into_the_review_job(self, db_session, monkeypatch) -> None:
        """run_review_job runs the observation after the pipeline; a failure in
        it never fails the review."""
        from ido.db.models import JobStatus
        from ido.review.jobs import run_review_job

        pr, first = _first(db_session)
        job = _new_job(db_session, pr, SHA_2)
        pull = {**PULL, "head": {**PULL["head"], "sha": SHA_2}}
        gh = _gh({f"{PATH}@{SHA_2}": V2_FIXED}, pull=pull, files=FILES)
        llm = FakeLLM([_response()])
        monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(llm))
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)
        run_review_job(str(job.id))
        db_session.expire_all()
        assert db_session.get(ReviewJob, job.id).status == JobStatus.succeeded.value
        assert _outcome(db_session, first.id).outcome == "fixed"

    def test_tracking_failure_does_not_fail_the_job(self, db_session, monkeypatch) -> None:
        from ido.db.models import JobStatus
        from ido.review.jobs import run_review_job

        pr, _first_f = _first(db_session)
        job = _new_job(db_session, pr, SHA_2)
        pull = {**PULL, "head": {**PULL["head"], "sha": SHA_2}}
        gh = _gh({}, pull=pull, files=FILES)
        llm = FakeLLM([_response()])
        monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(llm))
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)

        def boom(*a, **k):
            raise RuntimeError("tracking exploded")

        monkeypatch.setattr("ido.outcomes.observe_after_review", boom)
        run_review_job(str(job.id))
        db_session.expire_all()
        assert db_session.get(ReviewJob, job.id).status == JobStatus.succeeded.value


def _pr_event(action: str, *, merged: bool = False, repo_id: int = 10, number: int = 7) -> dict:
    return {
        "action": action,
        "number": number,
        "pull_request": {
            "number": number,
            "state": "closed" if action == "closed" else "open",
            "merged": merged,
            "closed_at": "2026-11-15T10:00:00Z" if action == "closed" else None,
            "draft": False,
            "head": {"sha": SHA_2, "ref": "feature/x"},
            "base": {"sha": "0" * 40, "ref": "main"},
            "user": {"login": "dev"},
            "title": "Add retry helper",
        },
        "repository": {"id": repo_id, "full_name": "org/repo", "default_branch": "main"},
        "installation": {"id": 1, "account": {"login": "org", "type": "Organization"}},
    }


class TestClosedAndReopened:
    def test_merged_with_open_finding_is_ignored(self, db_session) -> None:
        pr, first = _first(db_session)
        assert on_pull_request_state(db_session, _pr_event("closed", merged=True)) == {
            "findings": 1
        }
        db_session.commit()
        row = _outcome(db_session, first.id)
        assert row.outcome == "ignored"
        assert row.detail["merged"] is True
        assert "merged" in row.reason
        assert db_session.get(PullRequest, pr.id).state == "closed"

    def test_fixed_stays_fixed_when_merged(self, db_session) -> None:
        pr, first = _first(db_session)
        job = _new_job(db_session, pr, SHA_2)
        _observe(db_session, pr, SHA_2, _gh({f"{PATH}@{SHA_2}": V2_FIXED}), job.id)
        on_pull_request_state(db_session, _pr_event("closed", merged=True))
        db_session.commit()
        assert _outcome(db_session, first.id).outcome == "fixed"

    def test_reopened_goes_back_to_open(self, db_session) -> None:
        pr, first = _first(db_session)
        on_pull_request_state(db_session, _pr_event("closed"))
        db_session.commit()
        row = _outcome(db_session, first.id)
        assert row.outcome == "ignored" and row.detail["merged"] is False
        on_pull_request_state(db_session, _pr_event("reopened"))
        db_session.commit()
        assert _outcome(db_session, first.id).outcome == "open"

    def test_unknown_pr_or_other_action_is_a_no_op(self, db_session) -> None:
        _first(db_session)
        assert on_pull_request_state(db_session, _pr_event("closed", repo_id=999)) is None
        assert on_pull_request_state(db_session, _pr_event("closed", number=99)) is None
        assert on_pull_request_state(db_session, _pr_event("edited")) is None

    def test_closed_webhook_end_to_end(self, db_session, signed_headers, monkeypatch) -> None:
        monkeypatch.setattr("ido.review.ingest.enqueue_review_job", lambda job_id: None)
        from ido.api.app import app

        pr, first = _first(db_session)
        body = json.dumps(_pr_event("closed", merged=True)).encode()
        with TestClient(app) as c:
            resp = c.post("/api/webhooks/github", content=body, headers=signed_headers(body))
            assert resp.status_code == 200
            assert resp.json()["status"] == "ignored"  # no review job for a close
            # a redelivery of the same GUID changes nothing
        assert _outcome(db_session, first.id).outcome == "ignored"

    def test_closed_webhook_survives_a_tracking_failure(
        self, db_session, signed_headers, monkeypatch
    ) -> None:
        from ido.api.app import app
        from ido.db.models import Delivery

        _first(db_session)

        def boom(*a, **k):
            raise RuntimeError("tracking exploded")

        monkeypatch.setattr("ido.outcomes.on_pull_request_state", boom)
        body = json.dumps(_pr_event("closed")).encode()
        headers = signed_headers(body)
        with TestClient(app) as c:
            resp = c.post("/api/webhooks/github", content=body, headers=headers)
        assert resp.status_code == 200
        db_session.expire_all()
        guid = headers["X-GitHub-Delivery"]
        assert db_session.scalar(select(Delivery).where(Delivery.delivery_guid == guid))


# --- GET /api/v1/stats/acceptance --------------------------------------------------


@pytest.fixture
def api(db_session):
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


_SEQ = iter(range(1, 10_000))


def _seed_repo(s, name: str, gh_id: int) -> PullRequest:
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
    return pr


def _posted_finding(
    s,
    pr: PullRequest,
    *,
    category="security",
    severity="high",
    observed: str | None = None,
    human: str | None = None,
    reason: str = "",
    age_days: int = 0,
    posted: bool = True,
    evidence: dict | None = None,
) -> Finding:
    n = next(_SEQ)
    job = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha="a" * 40)
    s.add(job)
    s.flush()
    review = Review(
        review_job_id=job.id,
        pull_request_id=pr.id,
        commit_sha=f"{n:040d}",
        status="posted",
        created_at=utcnow_naive() - timedelta(days=age_days),
    )
    s.add(review)
    s.flush()
    f = Finding(
        review_id=review.id,
        external_key=f"F-T{n:04d}",
        category=category,
        severity=severity,
        file_path="x.py",
        line_start=1,
        line_end=1,
        title=f"finding {n}",
        evidence=evidence or {"quotes": ["eval(user_input)"]},
        comment_id=1000 + n if posted else None,
    )
    s.add(f)
    s.flush()
    if observed:
        s.add(FindingOutcome(finding_id=f.id, outcome=observed, reason=f"ido: {observed}"))
    if human:
        r = Resolution(
            finding_id=f.id,
            resolution=human,
            previous_status="OPEN",
            reason=reason or "because",
            resolved_by="user:alice",
        )
        s.add(r)
        s.flush()
        s.add(FindingState(finding_id=f.id, status=human, last_resolution_id=r.id))
    s.flush()
    return f


def _seed_api(s) -> None:
    alpha = _seed_repo(s, "org/alpha", 201)
    beta = _seed_repo(s, "org/beta", 202)
    _posted_finding(s, alpha, observed="fixed")
    _posted_finding(s, alpha, human="RESOLVED", reason="good catch, fixed")
    _posted_finding(s, alpha, category="style", severity="low", human="DISMISSED", reason="style")
    _posted_finding(s, alpha, category="correctness", observed="ignored")
    _posted_finding(s, alpha, category="correctness")  # open
    _posted_finding(s, alpha, observed="fixed", human="FALSE_POSITIVE", reason="not reachable")
    _posted_finding(
        s,
        alpha,
        observed="fixed",
        evidence={"quotes": ["x"], "provenance": {"static": [{"tool": "semgrep"}]}},
    )
    _posted_finding(s, alpha, posted=False)  # stored, never posted: not counted
    _posted_finding(s, alpha, observed="fixed", age_days=60)  # outside a 30-day window
    _posted_finding(s, beta, human="DISMISSED", reason="beta secret reason")
    _posted_finding(s, beta, observed="fixed")
    s.commit()


class TestAcceptanceApi:
    def test_requires_a_key(self, api) -> None:
        c, _ = api
        assert c.get("/api/v1/stats/acceptance").status_code == 401

    def test_empty_state(self, api) -> None:
        c, s = api
        token = _key(s, "viewer", "VIEWER")
        body = c.get("/api/v1/stats/acceptance", headers=_h(token)).json()
        assert body["totals"]["posted"] == 0
        assert body["totals"]["acceptanceRate"] is None
        assert body["byRepository"] == [] and body["recent"] == []

    def test_counts_rates_and_breakdowns(self, api) -> None:
        c, s = api
        _seed_api(s)
        token = _key(s, "lead", "VIEWER")
        body = c.get("/api/v1/stats/acceptance", headers=_h(token)).json()
        assert body["scope"] == "all" and body["days"] == 30
        t = body["totals"]
        # alpha: fixed x2 (one is semgrep), accepted, dismissed, ignored, open, rejected;
        # beta: dismissed, fixed
        assert t["posted"] == 9
        assert (t["fixed"], t["accepted"], t["dismissed"], t["rejected"]) == (3, 1, 2, 1)
        assert (t["ignored"], t["open"], t["decided"]) == (1, 1, 8)
        assert t["acceptanceRate"] == round(4 / 8, 3)
        assert t["dismissalRate"] == round(3 / 8, 3)

        repos = {r["fullName"]: r for r in body["byRepository"]}
        assert repos["org/alpha"]["posted"] == 7 and repos["org/beta"]["posted"] == 2
        cats = {r["category"]: r for r in body["byCategory"]}
        assert cats["correctness"]["ignored"] == 1 and cats["correctness"]["open"] == 1
        assert cats["correctness"]["acceptanceRate"] == 0.0
        sev = {r["severity"]: r for r in body["bySeverity"]}
        assert sev["low"]["dismissed"] == 1
        agents = {r["agent"]: r for r in body["byAgent"]}
        assert agents["semgrep"]["fixed"] == 1
        assert agents["security"]["posted"] == 5  # alpha 3 + beta 2 security, not semgrep
        assert agents["logic"]["posted"] == 2 and agents["quality"]["posted"] == 1

        recent = {r["findingKey"]: r for r in body["recent"]}
        assert len(recent) == 8
        human = [r for r in body["recent"] if r["outcome"] == "rejected"][0]
        assert human["reason"] == "not reachable" and human["decidedBy"] == "user:alice"
        machine = [r for r in body["recent"] if r["outcome"] == "ignored"][0]
        assert machine["decidedBy"] == "ido" and machine["reason"] == "ido: ignored"

    def test_window(self, api) -> None:
        c, s = api
        _seed_api(s)
        token = _key(s, "lead", "VIEWER")
        body = c.get("/api/v1/stats/acceptance?days=90", headers=_h(token)).json()
        assert body["totals"]["posted"] == 10
        assert c.get("/api/v1/stats/acceptance?days=0", headers=_h(token)).status_code == 400
        assert c.get("/api/v1/stats/acceptance?days=366", headers=_h(token)).status_code == 400

    def test_repo_limited_key_sees_only_its_repos(self, api) -> None:
        c, s = api
        _seed_api(s)
        token = _key(s, "beta-dev", "VIEWER", ["org/beta"])
        body = c.get("/api/v1/stats/acceptance", headers=_h(token)).json()
        assert body["scope"] == "repositories"
        assert body["totals"]["posted"] == 2
        assert [r["fullName"] for r in body["byRepository"]] == ["org/beta"]
        assert all(r["repository"] == "org/beta" for r in body["recent"])
        assert "good catch" not in json.dumps(body)  # alpha's reasons never leak

    def test_key_with_no_repos_sees_nothing(self, api) -> None:
        c, s = api
        _seed_api(s)
        token = _key(s, "nobody", "VIEWER", [])
        body = c.get("/api/v1/stats/acceptance", headers=_h(token)).json()
        assert body["totals"]["posted"] == 0 and body["recent"] == []


class TestAcceptanceQueries:
    def test_constant_number_of_queries_and_sql_matches_python_precedence(self, db_session) -> None:
        """Counts come from one GROUP BY and the recent list from one LIMIT
        query, however many findings there are; and the SQL CASE agrees with
        ido.outcomes.effective_outcome for every human/observed pair."""
        from sqlalchemy import event

        from ido.api.v1.acceptance import acceptance_overview
        from ido.api.v1.auth import Principal
        from ido.db.session import get_engine
        from ido.outcomes import effective_outcome

        pr = _seed_repo(db_session, "org/many", 301)
        pairs = []
        for human in (None, "RESOLVED", "DISMISSED", "FALSE_POSITIVE"):
            for observed in (None, "open", "fixed", "ignored"):
                for _ in range(5):
                    _posted_finding(db_session, pr, observed=observed, human=human)
                pairs.append((human, observed))
        db_session.commit()

        principal = Principal(
            user_id=1,
            login="lead",
            role="VIEWER",
            scopes=frozenset({"read"}),
            allowed_repositories=None,
            key_prefix="p",
        )
        statements: list[str] = []

        def count(conn, cursor, statement, *a) -> None:
            statements.append(statement)

        engine = get_engine()
        event.listen(engine, "before_cursor_execute", count)
        try:
            body = acceptance_overview(db_session, principal, days=30)
        finally:
            event.remove(engine, "before_cursor_execute", count)
        # 3 base queries + 4 fixed ones for the dashboard (per day, per PR, PR titles, first
        # posted day): still a constant number, never one per finding or per PR
        assert len([s for s in statements if s.lstrip().upper().startswith("SELECT")]) <= 7
        assert any("GROUP BY" in s.upper() for s in statements)

        expected = _empty_counts()
        for human, observed in pairs:
            expected[effective_outcome(human, observed)] += 5
        t = body["totals"]
        assert {k: t[k] for k in expected} == expected
        assert len(body["recent"]) == 20


def _empty_counts() -> dict[str, int]:
    return {k: 0 for k in ("open", "fixed", "accepted", "dismissed", "rejected", "ignored")}


class TestAgentParity:
    """The SQL grouping labels every finding with exactly what views._tool_name
    (the finding's provenance everywhere else) says."""

    SHAPES: list = [
        {"quotes": ["x"]},
        {"provenance": {"static": [{"tool": "semgrep", "rule_id": "r1"}]}},
        {"provenance": {"static": [{"tool": "CodeQL"}]}},
        {"provenance": {"static": [{"rule_id": "no-tool"}]}},  # -> "static"
        {"provenance": {"static": ["junk", {"tool": "codeql"}]}},  # first dict entry
        {"provenance": {"static": []}},
        {"provenance": {"static": "not-a-list"}},
        {"provenance": "not-a-dict"},
        {"source": "semgrep"},
        {"source": "Reviewer"},
        {"source": {"tool": "semgrep"}},
        {"source": {"tool": "pylint"}},  # not a static tool, no kind: agent
        {"source": {"name": "codeql"}},
        {"source": {"kind": "tool", "name": "bandit"}},
        {"source": {"kind": "tool"}},  # -> "static"
        {"source": {"agent": "security-specialist"}},
        {"provenance": {"static": [{"tool": "semgrep"}]}, "source": "codeql"},
        {},
    ]

    def test_sql_agent_label_matches_tool_name(self, db_session) -> None:
        from ido.api.v1.acceptance import acceptance_overview
        from ido.api.v1.auth import Principal
        from ido.api.v1.views import AGENT_TYPE_BY_CATEGORY, _tool_name

        pr = _seed_repo(db_session, "org/parity", 401)
        expected: dict[str, int] = {}
        for i, ev in enumerate(self.SHAPES):
            f = _posted_finding(
                db_session, pr, category="correctness", severity=f"s{i}", evidence=ev
            )
            label = _tool_name(f) or AGENT_TYPE_BY_CATEGORY["correctness"]
            expected[label] = expected.get(label, 0) + 1
        db_session.commit()
        principal = Principal(
            user_id=1,
            login="lead",
            role="VIEWER",
            scopes=frozenset({"read"}),
            allowed_repositories=None,
            key_prefix="p",
        )
        body = acceptance_overview(db_session, principal, days=30)
        assert {r["agent"]: r["posted"] for r in body["by_agent"]} == expected
        assert {"static", "semgrep", "codeql", "logic"} <= set(expected)

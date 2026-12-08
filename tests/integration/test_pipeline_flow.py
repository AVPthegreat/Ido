"""The vertical slice end-to-end: webhook rows → job runner → pipeline → poster.

All externals faked (LLM, GitHub); sqlite for state. This is the DoD test:
- bad-anchor draft rejected by G0, provably not posted
- every step present in audit_events
- re-run at the same SHA posts nothing new
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ido.db.models import (
    AuditEvent,
    Finding,
    GateCheck,
    Installation,
    JobStatus,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
    ReviewStatus,
)
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from ido.llm.router import ModelRouter

FILES = [
    {
        "filename": "src/retry.py",
        "status": "modified",
        "patch": """\
--- a/src/retry.py
+++ b/src/retry.py
@@ -1,4 +1,7 @@
 MAX_RETRIES = 3
 # helper below
 def run(task):
-    for i in range(0, MAX_RETRIES + 1):
+    for i in range(0, MAX_RETRIES + 1):
+        try:
+            return task()
+        except Exception:
+            continue
""",
    }
]

PULL = {
    "number": 7,
    "title": "Add retry helper",
    "body": "Fixes #12",
    "state": "open",
    "head": {"sha": "aaa111bbb222ccc333ddd444eee555fff666aaa", "ref": "feature/x"},
    "base": {"sha": "0000000000000000000000000000000000000000", "ref": "main"},
}

LLM_RESPONSE = {
    "findings": [
        {
            "file_path": "src/retry.py",
            "line_start": 3,
            "line_end": 4,
            "category": "correctness",
            "severity": "high",
            "title": "Retry loop runs MAX_RETRIES + 1 times",
            "description": (
                "range(0, MAX_RETRIES + 1) makes MAX_RETRIES + 1 attempts, one too many."
            ),
            "evidence": ["for i in range(0, MAX_RETRIES + 1):"],
            "suggested_fix": "Use range(0, MAX_RETRIES).",
            "confidence": 0.92,
        },
        {
            "file_path": "src/retry.py",
            "line_start": 500,
            "line_end": 600,
            "category": "security",
            "severity": "critical",
            "title": "Imaginary vulnerability far outside the diff",
            "description": "This draft anchors at lines that do not exist in any hunk.",
            "evidence": [],
            "suggested_fix": "",
            "confidence": 0.99,
        },
        {
            "file_path": "src/retry.py",
            "line_start": 6,
            "line_end": 7,
            "category": "style",
            "severity": "low",
            "title": "Missing docstring on run",
            "description": "Consider adding a docstring.",
            "evidence": [],
            "suggested_fix": "",
            "confidence": 0.8,
        },
    ],
    "injection_flag": False,
    "summary": "One verified correctness issue.",
}


def _seed(session):
    installation = Installation(installation_id=1, account_login="org", account_type="Organization")
    session.add(installation)
    session.flush()
    repo = Repository(github_repo_id=10, installation_id=installation.id, full_name="org/repo")
    session.add(repo)
    session.flush()
    pr = PullRequest(repository_id=repo.id, number=7, head_sha=PULL["head"]["sha"])
    session.add(pr)
    session.flush()
    job = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha=PULL["head"]["sha"])
    session.add(job)
    session.commit()
    return job, pr, repo


class TestPipelineFlow:
    def test_full_slice(self, db_session, monkeypatch: pytest.MonkeyPatch) -> None:
        job, pr, repo = _seed(db_session)
        fake_llm = FakeLLM([LLM_RESPONSE])
        fake_gh = FakeGitHubClient(pull=PULL, files=FILES)

        from ido.review.jobs import run_review_job

        monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(fake_llm))
        monkeypatch.setattr(
            "ido.review.jobs.build_github_client", lambda session, repository: fake_gh
        )
        run_review_job(str(job.id))
        db_session.expire_all()

        # job lifecycle
        job = db_session.get(ReviewJob, job.id)
        assert job.status == JobStatus.succeeded.value
        assert job.attempt == 1
        assert job.usage["model"] == "fake-model"

        # review posted exactly once
        review = db_session.scalar(select(Review))
        assert review.status == ReviewStatus.posted.value
        assert review.comment_id == 42424242

        # findings: one passed+posted, two rejected (bad anchor, nitpick)
        findings = list(db_session.scalars(select(Finding).order_by(Finding.id)))
        assert len(findings) == 3
        by_title = {f.title: f for f in findings}
        good = by_title["Retry loop runs MAX_RETRIES + 1 times"]
        bad_anchor = by_title["Imaginary vulnerability far outside the diff"]
        nitpick = by_title["Missing docstring on run"]
        assert good.gate_status == "passed" and good.comment_id is not None
        assert bad_anchor.gate_status == "rejected" and bad_anchor.comment_id is None
        # each posted finding records its own inline comment id (proof edits use it)
        (posted,) = fake_gh.review_comments[review.comment_id]
        assert good.inline_comment_id == posted["id"] and bad_anchor.inline_comment_id is None
        assert nitpick.gate_status == "rejected"
        assert bad_anchor.gate_reason == {"rejection": "lines outside changed hunk"}

        # gate checks recorded for every finding
        checks = list(db_session.scalars(select(GateCheck)))
        assert len(checks) >= 3 + 4  # rejected: 1-2 checks; passed: 6
        check_names = {c.check_name for c in checks}
        assert {
            "file_in_diff",
            "anchor_in_hunk",
            "duplicate_claim",
            "comment_budget",
        } <= check_names

        # posted inline comment anchors at the good finding only
        post = next(c for c in fake_gh.calls if c["op"] == "post_review")
        assert len(post["comments"]) == 1
        assert post["comments"][0]["path"] == "src/retry.py"
        assert post["comments"][0]["line"] == 3
        assert "MAX_RETRIES" in post["comments"][0]["body"]
        assert "🟠 **High** · `correctness`" in post["comments"][0]["body"]

        # audit trail: every step of Section 3 present, in order
        actions = [a.action for a in db_session.scalars(select(AuditEvent).order_by(AuditEvent.id))]
        expected_prefix = [
            "job_started",
            "pr_fetched",
            "context_built",
            "static_analysis_completed",
            "review_produced",
            "gate_completed",
            "review_planned",
            "review_posted",
            "job_finished",
        ]
        assert actions == expected_prefix

    def test_rerun_same_sha_posts_nothing_new(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        job, pr, repo = _seed(db_session)
        fake_llm = FakeLLM([LLM_RESPONSE, LLM_RESPONSE])
        fake_gh = FakeGitHubClient(pull=PULL, files=FILES)
        from ido.review.jobs import run_review_job

        monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(fake_llm))
        monkeypatch.setattr(
            "ido.review.jobs.build_github_client", lambda session, repository: fake_gh
        )
        run_review_job(str(job.id))
        job2 = ReviewJob(pull_request_id=pr.id, trigger="retry", commit_sha=PULL["head"]["sha"])
        db_session.add(job2)
        db_session.commit()
        run_review_job(str(job2.id))
        db_session.expire_all()

        reviews = list(db_session.scalars(select(Review)))
        assert len(reviews) == 2
        statuses = sorted(r.status for r in reviews)
        assert statuses == ["posted", "skipped"]
        posts = [c for c in fake_gh.calls if c["op"] == "post_review"]
        assert len(posts) == 1  # no duplicate posting

    def test_job_failure_marks_and_reraises(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        job, pr, repo = _seed(db_session)
        from ido.review.jobs import run_review_job

        def boom() -> None:
            raise RuntimeError("llm exploded")

        monkeypatch.setattr("ido.review.jobs.build_router", boom)
        with pytest.raises(RuntimeError):
            run_review_job(str(job.id))
        db_session.expire_all()
        job = db_session.get(ReviewJob, job.id)
        assert job.status == JobStatus.failed.value
        assert "llm exploded" in (job.error or "")


# ---------------------------------------------------------------------------
# Phase 2 hardening: staleness, 422, kill switch, severity threshold
# ---------------------------------------------------------------------------

from ido.github.client import GitHubError  # noqa: E402
from ido.repo_config import RepoConfig  # noqa: E402

MOVED_FILES = [
    {
        "filename": "src/retry.py",
        "status": "modified",
        "patch": """\
--- a/src/retry.py
+++ b/src/retry.py
@@ -10,1 +10,3 @@
     prelude()
+    for i in range(0, MAX_RETRIES + 1):
+        return task()
""",
    }
]

GONE_FILES = [
    {
        "filename": "src/unrelated.py",
        "status": "added",
        "patch": """\
--- /dev/null
+++ b/src/unrelated.py
@@ -0,0 +1,1 @@
+print("hello")
""",
    }
]


def _pull_with_sha(sha: str) -> dict:
    return {**PULL, "head": {**PULL["head"], "sha": sha}}


class TestStalenessHardening:
    def test_head_move_reanchors_before_posting(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ido.review.pipeline import run_pipeline

        job, pr, repo = _seed(db_session)
        fake_gh = FakeGitHubClient(
            pull_by_call=[_pull_with_sha(PULL["head"]["sha"]), _pull_with_sha("bbb222ddd")],
            files_by_call=[FILES, MOVED_FILES],
        )
        run_pipeline(
            db_session,
            job=job,
            pull_request=pr,
            repository=repo,
            llm=FakeLLM([LLM_RESPONSE]),
            github=fake_gh,
        )
        db_session.expire_all()

        actions = [a.action for a in db_session.scalars(select(AuditEvent).order_by(AuditEvent.id))]
        assert "head_moved" in actions
        assert "finding_reanchored" in actions

        # the comment landed on the NEW line number, not the stale one
        post = next(c for c in fake_gh.calls if c["op"] == "post_review")
        assert post["comments"][0]["line"] == 11

        finding = db_session.scalar(select(Finding).where(Finding.gate_status == "passed"))
        assert finding.line_start == 11
        assert finding.anchor_sha == "bbb222ddd"

    def test_head_move_drops_unmatchable(self, db_session, monkeypatch: pytest.MonkeyPatch) -> None:
        from ido.review.pipeline import run_pipeline

        job, pr, repo = _seed(db_session)
        fake_gh = FakeGitHubClient(
            pull_by_call=[_pull_with_sha(PULL["head"]["sha"]), _pull_with_sha("bbb222ddd")],
            files_by_call=[FILES, GONE_FILES],
        )
        run_pipeline(
            db_session,
            job=job,
            pull_request=pr,
            repository=repo,
            llm=FakeLLM([LLM_RESPONSE]),
            github=fake_gh,
        )
        db_session.expire_all()

        actions = [a.action for a in db_session.scalars(select(AuditEvent).order_by(AuditEvent.id))]
        assert "finding_dropped_stale" in actions
        post = next(c for c in fake_gh.calls if c["op"] == "post_review")
        assert post["comments"] == []  # nothing mispositioned
        finding = db_session.scalar(select(Finding).where(Finding.gate_status == "passed"))
        assert finding is None  # dropped findings are rejected, not posted

    def test_422_triggers_one_reanchor_retry(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ido.review.pipeline import run_pipeline

        job, pr, repo = _seed(db_session)
        fake_gh = FakeGitHubClient(
            pull=PULL,
            files=FILES,
            post_review_errors=[GitHubError(422, "stale position")],
        )
        result = run_pipeline(
            db_session,
            job=job,
            pull_request=pr,
            repository=repo,
            llm=FakeLLM([LLM_RESPONSE]),
            github=fake_gh,
        )
        db_session.expire_all()

        assert result.posted is True
        actions = [a.action for a in db_session.scalars(select(AuditEvent).order_by(AuditEvent.id))]
        assert "post_stale_422" in actions
        posts = [c for c in fake_gh.calls if c["op"] == "post_review"]
        assert len(posts) == 2  # failed attempt + retried post


class TestKillSwitchAndThresholds:
    def test_repo_disabled_skips_everything(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ido.review.pipeline import run_pipeline

        job, pr, repo = _seed(db_session)
        fake_gh = FakeGitHubClient(pull=PULL, files=FILES)
        result = run_pipeline(
            db_session,
            job=job,
            pull_request=pr,
            repository=repo,
            llm=FakeLLM([LLM_RESPONSE]),
            github=fake_gh,
            repo_config=RepoConfig(enabled=False),
        )
        db_session.expire_all()
        review = db_session.scalar(select(Review))
        assert review.status == ReviewStatus.skipped.value
        assert not any(c["op"] == "post_review" for c in fake_gh.calls)
        actions = [a.action for a in db_session.scalars(select(AuditEvent))]
        assert "repo_disabled" in actions
        assert result.review_id == review.id

    def test_severity_threshold_filters_postable(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from ido.review.pipeline import run_pipeline

        medium_response = {
            **LLM_RESPONSE,
            "findings": [
                {**LLM_RESPONSE["findings"][0], "severity": "medium"},
            ],
        }
        job, pr, repo = _seed(db_session)
        fake_gh = FakeGitHubClient(pull=PULL, files=FILES)
        run_pipeline(
            db_session,
            job=job,
            pull_request=pr,
            repository=repo,
            llm=FakeLLM([medium_response]),
            github=fake_gh,
            repo_config=RepoConfig(severity_threshold="high"),
        )
        db_session.expire_all()

        post = next(c for c in fake_gh.calls if c["op"] == "post_review")
        assert post["comments"] == []
        finding = db_session.scalar(select(Finding))
        assert finding.gate_status == "rejected"
        assert "severity threshold" in finding.gate_reason["rejection"]

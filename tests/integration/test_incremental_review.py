"""Incremental re-review on push, end to end with a fake GitHub and a fake LLM.

Push 1 (head A) gets a full review. Push 2 (head B) changes one function:
only that hunk goes to the model, the finding of push 1 on untouched code is
listed as still open, and the review records what it saved. A force-push
(old head unreachable or history diverged) falls back to a full review;
rapid pushes are debounced; the per-PR limits pause re-reviews.
"""

from __future__ import annotations

import uuid
from datetime import timedelta

import pytest
from sqlalchemy import select

from ido.db.models import (
    AuditEvent,
    GateCheck,
    Installation,
    JobStatus,
    LlmSpend,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
    ReviewStatus,
    utcnow_naive,
)
from ido.github.fake import FakeGitHubClient
from ido.llm.budget import BudgetGuard, budget_router
from ido.llm.client import FakeLLM
from ido.llm.router import ModelRouter
from ido.repo_config import RepoConfig

SHA_A = "a" * 40
SHA_B = "b" * 40
SHA_C = "c" * 40

HUNK_1 = """\
@@ -1,3 +1,4 @@
 import os
+import sys  # for argv

 def a():"""

# a second PR file the pushes never touch
UTIL = {
    "filename": "src/util.py",
    "status": "modified",
    "patch": """\
@@ -1,2 +1,3 @@
 def helper():
-    pass
+    value = compute_util_marker()
+    return value""",
}

FILES_A = [
    UTIL,
    {
        "filename": "src/app.py",
        "status": "modified",
        "patch": HUNK_1
        + """
@@ -20,2 +21,2 @@
 def b(x):
-    return x
+    return x * 2""",
    },
]

FILES_B = [
    UTIL,
    {
        "filename": "src/app.py",
        "status": "modified",
        "patch": HUNK_1
        + """
@@ -20,2 +21,4 @@
 def b(x):
-    return x
+    if x is None:
+        return x.value
+    return x * 2""",
    },
]

COMPARE_A_B = {
    "status": "ahead",
    "ahead_by": 1,
    "total_commits": 1,
    "commits": [{"sha": SHA_B, "parents": [{"sha": SHA_A}]}],
    "files": [
        {
            "filename": "src/app.py",
            "status": "modified",
            "patch": """\
@@ -21,2 +21,4 @@
 def b(x):
+    if x is None:
+        return x.value
     return x * 2""",
        }
    ],
}

UNUSED_IMPORT = {
    "file_path": "src/app.py",
    "line_start": 2,
    "line_end": 2,
    "category": "correctness",
    "severity": "medium",
    "title": "sys is imported but never used",
    "description": "The new import is unused.",
    "evidence": ["import sys  # for argv"],
    "suggested_fix": "Remove it.",
    "confidence": 0.9,
}

NONE_DEREF = {
    "file_path": "src/app.py",
    "line_start": 22,
    "line_end": 23,
    "category": "correctness",
    "severity": "high",
    "title": "Dereferences x right after checking it is None",
    "description": "`x.value` runs when x is None: AttributeError.",
    "evidence": ["return x.value"],
    "suggested_fix": "Return a default instead.",
    "confidence": 0.95,
}


def _resp(*findings: dict) -> dict:
    return {"findings": list(findings), "injection_flag": False, "summary": "review"}


def _pull(sha: str, base_ref: str = "main") -> dict:
    return {
        "number": 7,
        "title": "Tweak b",
        "body": "",
        "state": "open",
        "head": {"sha": sha, "ref": "feature/x"},
        "base": {"sha": "0" * 40, "ref": base_ref},
    }


@pytest.fixture(autouse=True)
def _no_surrounding(monkeypatch: pytest.MonkeyPatch) -> None:
    # the fake has no file contents; keep the prompt to the diff itself
    monkeypatch.setenv("IDO_CONTEXT_SURROUNDING_LINES", "0")
    from ido.core.config import get_settings

    get_settings.cache_clear()


def _seed(session) -> tuple[PullRequest, Repository]:
    inst = Installation(installation_id=1, account_login="org", account_type="Organization")
    session.add(inst)
    session.flush()
    repo = Repository(github_repo_id=10, installation_id=inst.id, full_name="org/repo")
    session.add(repo)
    session.flush()
    pr = PullRequest(repository_id=repo.id, number=7, head_sha=SHA_A, author_login="dev")
    session.add(pr)
    session.commit()
    return pr, repo


def _run(
    session,
    pr: PullRequest,
    repo: Repository,
    *,
    sha: str,
    files: list[dict],
    llm: FakeLLM,
    compares: dict | None = None,
    trigger: str = "webhook",
    base_ref: str = "main",
    cfg: RepoConfig | None = None,
    budget: bool = False,
):
    from ido.review.pipeline import run_pipeline

    pr.head_sha = sha
    job = ReviewJob(pull_request_id=pr.id, trigger=trigger, commit_sha=sha)
    session.add(job)
    session.commit()
    gh = FakeGitHubClient(pull=_pull(sha, base_ref), files=files, compares=compares or {})
    router = ModelRouter.single(llm)
    guard = None
    if budget:
        guard = BudgetGuard.for_job(session, review_job_id=job.id, installation_id=None)
        router = budget_router(router, guard)
    result = run_pipeline(
        session,
        job=job,
        pull_request=pr,
        repository=repo,
        llm=router.default,
        github=gh,
        router=router,
        budget=guard,
        repo_config=cfg,
    )
    if guard is not None:
        guard.flush(session)
        session.commit()
    review = session.get(Review, result.review_id)
    return result, gh, review, job


def _first_push(session, *, budget: bool = False):
    pr, repo = _seed(session)
    llm = FakeLLM([_resp(UNUSED_IMPORT)], cost_per_call=0.01 if budget else 0.0)
    _, gh, review, _ = _run(session, pr, repo, sha=SHA_A, files=FILES_A, llm=llm, budget=budget)
    assert review.status == ReviewStatus.posted.value
    assert review.models["incremental"]["mode"] == "full"
    assert review.models["incremental"]["reviewed_sha"] == SHA_A
    return pr, repo


def _diff_sent(llm: FakeLLM) -> str:
    return llm.calls[-1]["user"]


class TestIncremental:
    def test_small_push_reviews_only_the_new_hunk(self, db_session) -> None:
        pr, repo = _first_push(db_session)
        llm = FakeLLM([_resp(NONE_DEREF, UNUSED_IMPORT)])

        result, gh, review, _ = _run(
            db_session,
            pr,
            repo,
            sha=SHA_B,
            files=FILES_B,
            llm=llm,
            compares={f"{SHA_A}...{SHA_B}": COMPARE_A_B},
        )

        sent = _diff_sent(llm)
        assert "return x.value" in sent
        assert "compute_util_marker" not in sent  # the untouched file is not re-sent
        # the touched file's other hunk is read-only context, and the agent is told so
        assert "import sys" in sent
        assert "Review scope (incremental review)" in sent and "src/app.py:21-24" in sent
        meta = review.models["incremental"]
        assert meta["mode"] == "incremental"
        assert meta["since_sha"] == SHA_A and meta["reviewed_sha"] == SHA_B
        assert (
            meta["reviewed_changed_lines"],
            meta["sent_changed_lines"],
            meta["full_changed_lines"],
        ) == (4, 5, 8)
        # the earlier finding re-reported on the unchanged hunk is a repeat, not a new comment
        repeat = db_session.scalar(
            select(GateCheck).where(GateCheck.check_name == "repeat_of_open")
        )
        assert repeat is not None

        post = next(c for c in gh.calls if c["op"] == "post_review")
        # the new bug, anchored on the PR diff's own line; the re-reported
        # import finding sits outside the reviewed hunks and is not reposted
        assert [(c["path"], c["line"]) for c in post["comments"]] == [("src/app.py", 22)]
        assert "Incremental review" in post["body"]
        assert "Still open from earlier commits (1)" in post["body"]
        assert "src/app.py:2" in post["body"]
        assert result.posted

    def test_force_push_falls_back_to_full(self, db_session) -> None:
        pr, repo = _first_push(db_session)
        llm = FakeLLM([_resp()])

        # no compare scripted: the fake answers 404 like GitHub for a lost commit
        _, gh, review, _ = _run(db_session, pr, repo, sha=SHA_B, files=FILES_B, llm=llm)

        assert "compute_util_marker" in _diff_sent(llm)
        meta = review.models["incremental"]
        assert meta["mode"] == "full" and "unreachable" in meta["reason"]
        assert any(c["op"] == "compare_commits" for c in gh.calls)

    def test_diverged_history_and_base_merge_fall_back_to_full(self, db_session) -> None:
        pr, repo = _first_push(db_session)
        diverged = {**COMPARE_A_B, "status": "diverged"}
        _, _, review, _ = _run(
            db_session,
            pr,
            repo,
            sha=SHA_B,
            files=FILES_B,
            llm=FakeLLM([_resp()]),
            compares={f"{SHA_A}...{SHA_B}": diverged},
        )
        assert review.models["incremental"]["mode"] == "full"
        assert "force-push or rebase" in review.models["incremental"]["reason"]

        merged = {
            **COMPARE_A_B,
            "commits": [{"sha": SHA_C, "parents": [{"sha": SHA_B}, {"sha": "d" * 40}]}],
        }
        _, _, review, _ = _run(
            db_session,
            pr,
            repo,
            sha=SHA_C,
            files=FILES_B,
            llm=FakeLLM([_resp()]),
            compares={f"{SHA_B}...{SHA_C}": merged},
        )
        assert review.models["incremental"]["mode"] == "full"
        assert "merged" in review.models["incremental"]["reason"]

    def test_retargeted_base_falls_back_to_full(self, db_session) -> None:
        pr, repo = _first_push(db_session)
        _, _, review, _ = _run(
            db_session,
            pr,
            repo,
            sha=SHA_B,
            files=FILES_B,
            llm=FakeLLM([_resp()]),
            compares={f"{SHA_A}...{SHA_B}": COMPARE_A_B},
            base_ref="release",
        )
        assert review.models["incremental"]["mode"] == "full"
        assert "base branch changed" in review.models["incremental"]["reason"]

    def test_same_head_again_costs_nothing(self, db_session) -> None:
        pr, repo = _first_push(db_session)
        llm = FakeLLM([])
        result, gh, review, _ = _run(db_session, pr, repo, sha=SHA_A, files=FILES_A, llm=llm)
        assert llm.calls == []
        assert review.status == ReviewStatus.skipped.value
        assert not any(c["op"] in ("post_review", "post_issue_comment") for c in gh.calls)

    def test_repo_can_turn_incremental_off(self, db_session) -> None:
        pr, repo = _first_push(db_session)
        llm = FakeLLM([_resp()])
        _, _, review, _ = _run(
            db_session,
            pr,
            repo,
            sha=SHA_B,
            files=FILES_B,
            llm=llm,
            compares={f"{SHA_A}...{SHA_B}": COMPARE_A_B},
            cfg=RepoConfig(incremental=False),
        )
        assert "compute_util_marker" in _diff_sent(llm)
        assert review.models["incremental"]["mode"] == "full"

    def test_saved_cost_is_recorded(self, db_session) -> None:
        pr, repo = _first_push(db_session, budget=True)
        llm = FakeLLM([_resp()], cost_per_call=0.01)
        _, _, review, _ = _run(
            db_session,
            pr,
            repo,
            sha=SHA_B,
            files=FILES_B,
            llm=llm,
            compares={f"{SHA_A}...{SHA_B}": COMPARE_A_B},
            budget=True,
        )
        meta = review.models["incremental"]
        assert meta["mode"] == "incremental"
        # 0.01 * (8 / 5 - 1), under the cap (the full review cost 0.01)
        assert meta["saved_usd_estimate"] == pytest.approx(0.006)

        from ido.api.v1.auth import Principal
        from ido.api.v1.spend import spend_overview

        everyone = Principal(
            user_id=1,
            login="t",
            role="VIEWER",
            scopes=frozenset({"read"}),
            allowed_repositories=None,
            key_prefix="x",
        )
        reviews = spend_overview(db_session, everyone, days=7)["reviews"]
        assert reviews["incremental"] == 1
        assert reviews["saved_usd"] == pytest.approx(0.006)


def _spend(session, pr: PullRequest, *, cost: float, ago_minutes: int = 5) -> None:
    job = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha="e" * 40)
    session.add(job)
    session.flush()
    session.add(
        LlmSpend(
            created_at=utcnow_naive() - timedelta(minutes=ago_minutes),
            review_job_id=job.id,
            role="reviewer",
            model="fake-model",
            cost_usd=cost,
        )
    )
    session.commit()


class TestLimits:
    def test_hourly_limit_pauses_and_notes_once(self, db_session, monkeypatch) -> None:
        monkeypatch.setenv("IDO_REREVIEW_MAX_PER_HOUR", "2")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        pr, repo = _first_push(db_session)
        _spend(db_session, pr, cost=0.01)
        _spend(db_session, pr, cost=0.01)

        llm = FakeLLM([])
        result, gh, review, _ = _run(
            db_session,
            pr,
            repo,
            sha=SHA_B,
            files=FILES_B,
            llm=llm,
            compares={f"{SHA_A}...{SHA_B}": COMPARE_A_B},
        )
        assert llm.calls == []
        assert review.status == ReviewStatus.skipped.value
        assert review.models["incremental"]["skip"] == "limit_hourly"
        # a paused review is not a saving
        assert review.models["incremental"]["saved_usd_estimate"] == 0.0
        assert not any(c["op"] == "post_review" for c in gh.calls)
        notes = [c for c in gh.calls if c["op"] == "post_issue_comment"]
        assert len(notes) == 1
        assert "Re-review paused" in notes[0]["body"] and "/ido review" in notes[0]["body"]

        # the next push while paused: no second note
        _, gh2, review2, _ = _run(db_session, pr, repo, sha=SHA_C, files=FILES_B, llm=llm)
        assert review2.models["incremental"]["skip"] == "limit_hourly"
        assert not any(c["op"] == "post_issue_comment" for c in gh2.calls)

        # an hour-old spend no longer counts
        old = list(db_session.scalars(select(LlmSpend)))
        for row in old:
            row.created_at = utcnow_naive() - timedelta(hours=2)
        db_session.commit()
        llm3 = FakeLLM([_resp()])
        _, _, review3, _ = _run(
            db_session,
            pr,
            repo,
            sha=SHA_B,
            files=FILES_B,
            llm=llm3,
            compares={f"{SHA_A}...{SHA_B}": COMPARE_A_B},
        )
        assert review3.status == ReviewStatus.posted.value
        # the paused pushes did not move the "last reviewed" commit
        assert review3.models["incremental"]["since_sha"] == SHA_A

    def test_budget_limit_and_forced_review(self, db_session, monkeypatch) -> None:
        monkeypatch.setenv("IDO_REREVIEW_MAX_USD_PER_PR", "0.05")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        pr, repo = _first_push(db_session)
        _spend(db_session, pr, cost=0.06, ago_minutes=300)

        llm = FakeLLM([])
        _, _, review, _ = _run(db_session, pr, repo, sha=SHA_B, files=FILES_B, llm=llm)
        assert llm.calls == []
        assert review.models["incremental"]["skip"] == "limit_budget"

        # .ido.yml cannot loosen the operator's limit
        _, _, review, _ = _run(
            db_session,
            pr,
            repo,
            sha=SHA_B,
            files=FILES_B,
            llm=llm,
            cfg=RepoConfig(rereview_max_usd_per_pr=500.0),
        )
        assert review.models["incremental"]["skip"] == "limit_budget"

        # a forced review (author/writer `/ido review`) runs, in full
        forced = FakeLLM([_resp()])
        _, _, review, _ = _run(
            db_session, pr, repo, sha=SHA_B, files=FILES_B, llm=forced, trigger="manual"
        )
        assert forced.calls and review.status == ReviewStatus.posted.value
        assert review.models["incremental"]["mode"] == "full"
        assert review.models["incremental"]["forced"] is True

    def test_ido_review_from_a_stranger_is_not_forced(self, db_session, monkeypatch) -> None:
        from ido.fixes.commands import parse_command
        from ido.fixes.service import handle_fix_command

        monkeypatch.setattr("ido.fixes.service.enqueue_review_job", lambda job_id: "rq")
        monkeypatch.setattr("ido.review.incremental.queued_in_redis", lambda jid, **_: True)
        pr, repo = _seed(db_session)
        gh = FakeGitHubClient(pull=_pull(SHA_A), files=FILES_A)
        cmd = parse_command("/ido review")
        assert cmd is not None
        out = handle_fix_command(
            db_session, gh, command=cmd, repository=repo, pr=pr, commenter="stranger"
        )
        job = db_session.get(ReviewJob, uuid.UUID(out["job_id"]))
        assert job.trigger == "comment"
        # the PR author is not forced either: on a public repo it can be anyone
        out = handle_fix_command(
            db_session, gh, command=cmd, repository=repo, pr=pr, commenter="dev"
        )
        assert db_session.get(ReviewJob, uuid.UUID(out["job_id"])).trigger == "comment"
        # a writer forces; a second writer command collapses into the queued one
        gh._permissions["boss"] = "write"
        out = handle_fix_command(
            db_session, gh, command=cmd, repository=repo, pr=pr, commenter="boss"
        )
        forced = db_session.get(ReviewJob, uuid.UUID(out["job_id"]))
        assert forced.trigger == "manual"
        again = handle_fix_command(
            db_session, gh, command=cmd, repository=repo, pr=pr, commenter="boss"
        )
        assert again["job_id"] == str(forced.id) and again.get("collapsed") is True


class TestDebounce:
    @pytest.fixture(autouse=True)
    def _redis(self, monkeypatch):
        """Which review jobs the (fake) RQ queue holds."""
        self.in_queue: set[str] = set()
        monkeypatch.setattr(
            "ido.review.incremental.queued_in_redis", lambda jid, **_: str(jid) in self.in_queue
        )

    def _job(self, session, pr, sha: str, minutes_ago: int, trigger: str = "webhook"):
        job = ReviewJob(
            pull_request_id=pr.id,
            trigger=trigger,
            commit_sha=sha,
            enqueued_at=utcnow_naive() - timedelta(minutes=minutes_ago),
        )
        session.add(job)
        session.commit()
        return job

    def test_only_the_newest_queued_push_is_reviewed(self, db_session, monkeypatch) -> None:
        pr, repo = _seed(db_session)
        older = self._job(db_session, pr, SHA_A, minutes_ago=2)
        newer = self._job(db_session, pr, SHA_B, minutes_ago=1)
        self.in_queue.add(str(newer.id))
        llm = FakeLLM([_resp()])
        gh = FakeGitHubClient(pull=_pull(SHA_B), files=FILES_B)
        monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(llm))
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)
        from ido.review.jobs import run_review_job

        run_review_job(str(older.id))
        db_session.expire_all()
        assert db_session.get(ReviewJob, older.id).status == JobStatus.succeeded.value
        assert llm.calls == [] and gh.calls == []
        superseded = db_session.scalar(
            select(AuditEvent).where(AuditEvent.action == "job_superseded")
        )
        assert superseded is not None and superseded.payload["newer_job_id"] == str(newer.id)

        run_review_job(str(newer.id))
        db_session.expire_all()
        assert len(llm.calls) == 1
        reviews = list(db_session.scalars(select(Review)))
        assert [r.commit_sha for r in reviews] == [SHA_B]

    def _wire(self, monkeypatch, llm, gh) -> None:
        monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(llm))
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)

    def test_stale_newer_job_does_not_block(self, db_session, monkeypatch) -> None:
        """A newer job queued long ago (lost by the queue) must not keep the
        newest head unreviewed."""
        pr, repo = _seed(db_session)
        older = self._job(db_session, pr, SHA_A, minutes_ago=40)
        self._job(db_session, pr, SHA_B, minutes_ago=30)  # never ran
        llm = FakeLLM([_resp()])
        self._wire(monkeypatch, llm, FakeGitHubClient(pull=_pull(SHA_B), files=FILES_B))
        from ido.review.jobs import run_review_job

        run_review_job(str(older.id))
        assert len(llm.calls) == 1

    def test_queued_forced_jobs_collapse(self, db_session, monkeypatch) -> None:
        pr, repo = _seed(db_session)
        older = self._job(db_session, pr, SHA_A, minutes_ago=2, trigger="manual")
        newer = self._job(db_session, pr, SHA_B, minutes_ago=1, trigger="manual")
        self.in_queue.add(str(newer.id))
        llm = FakeLLM([])
        self._wire(monkeypatch, llm, FakeGitHubClient(pull=_pull(SHA_B), files=FILES_B))
        from ido.review.jobs import run_review_job

        run_review_job(str(older.id))
        assert llm.calls == []

    def test_forced_job_is_never_debounced(self, db_session, monkeypatch) -> None:
        pr, repo = _seed(db_session)
        forced = self._job(db_session, pr, SHA_A, minutes_ago=2, trigger="manual")
        self._job(db_session, pr, SHA_B, minutes_ago=1)
        llm = FakeLLM([_resp()])
        gh = FakeGitHubClient(pull=_pull(SHA_B), files=FILES_B)
        monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(llm))
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)
        from ido.review.jobs import run_review_job

        run_review_job(str(forced.id))
        assert len(llm.calls) == 1


class TestMultiPipeline:
    def test_specialists_see_only_the_pushed_hunk(self, db_session, monkeypatch) -> None:
        from tests.integration.test_multi_pipeline import TRIAGE_CODE

        monkeypatch.setenv("IDO_PIPELINE", "multi")
        from ido.core.config import get_settings

        get_settings.cache_clear()

        def selector(call: dict) -> dict:
            if "TriageAgent" in call["system"]:
                return TRIAGE_CODE
            if "JudgeAgent" in call["system"]:
                return {"summary": "nothing", "decisions": []}
            return _resp()

        pr, repo = _seed(db_session)
        _, _, first, _ = _run(
            db_session, pr, repo, sha=SHA_A, files=FILES_A, llm=FakeLLM(selector=selector)
        )
        assert first.models["incremental"]["mode"] == "full"

        llm = FakeLLM(selector=selector)
        _, _, review, _ = _run(
            db_session,
            pr,
            repo,
            sha=SHA_B,
            files=FILES_B,
            llm=llm,
            compares={f"{SHA_A}...{SHA_B}": COMPARE_A_B},
        )
        assert review.models["incremental"]["mode"] == "incremental"
        specialist_calls = [c for c in llm.calls if "SpecialistAgent" in c["system"]]
        assert specialist_calls
        for call in specialist_calls:
            assert "return x.value" in call["user"]
            assert "compute_util_marker" not in call["user"]


class TestReviewFixes:
    def test_forced_review_of_same_head_has_a_cooldown(self, db_session) -> None:
        pr, repo = _first_push(db_session)
        first = FakeLLM([_resp()])
        _, _, review, _ = _run(
            db_session, pr, repo, sha=SHA_B, files=FILES_B, llm=first, trigger="manual"
        )
        assert first.calls and review.status == ReviewStatus.posted.value
        again = FakeLLM([])
        _, _, review, _ = _run(
            db_session, pr, repo, sha=SHA_B, files=FILES_B, llm=again, trigger="manual"
        )
        assert again.calls == []
        assert review.models["incremental"]["skip"] == "forced_recent"

    def test_review_without_incremental_record_gets_one_full_review(self, db_session) -> None:
        pr, repo = _first_push(db_session)
        legacy = db_session.scalar(select(Review))
        legacy.models = {k: v for k, v in legacy.models.items() if k != "incremental"}
        db_session.commit()
        llm = FakeLLM([_resp()])
        _, gh, review, _ = _run(
            db_session,
            pr,
            repo,
            sha=SHA_B,
            files=FILES_B,
            llm=llm,
            compares={f"{SHA_A}...{SHA_B}": COMPARE_A_B},
        )
        assert review.models["incremental"]["mode"] == "full"
        assert "no incremental record" in review.models["incremental"]["reason"]
        assert "compute_util_marker" in _diff_sent(llm)

    def test_base_change_beats_the_same_head_skip(self, db_session) -> None:
        pr, repo = _first_push(db_session)
        llm = FakeLLM([_resp()])
        _, _, review, _ = _run(
            db_session,
            pr,
            repo,
            sha=SHA_A,
            files=FILES_A,
            llm=llm,
            trigger="comment",
            base_ref="release",
        )
        assert llm.calls
        assert review.models["incremental"]["mode"] == "full"
        assert "base branch changed" in review.models["incremental"]["reason"]


class TestRecheckFixes:
    def test_bug_in_unchanged_hunk_of_a_touched_file_is_reported(self, db_session) -> None:
        pr, repo = _first_push(db_session)
        caller_bug = {
            **UNUSED_IMPORT,
            "line_start": 4,
            "line_end": 4,
            "severity": "high",
            "title": "a() still expects the old return type of b()",
            "description": "b() now returns x.value for None; a() is not updated.",
            "evidence": ["def a():"],
        }
        util_claim = {
            **caller_bug,
            "file_path": "src/util.py",
            "line_start": 2,
            "line_end": 2,
            "title": "helper is wrong",
            "evidence": ["def helper():"],
        }
        llm = FakeLLM([_resp(caller_bug, util_claim)])
        _, gh, review, _ = _run(
            db_session,
            pr,
            repo,
            sha=SHA_B,
            files=FILES_B,
            llm=llm,
            compares={f"{SHA_A}...{SHA_B}": COMPARE_A_B},
        )
        assert review.models["incremental"]["mode"] == "incremental"
        post = next(c for c in gh.calls if c["op"] == "post_review")
        # the caller in the touched file is reportable; the untouched file is not
        assert [(c["path"], c["line"]) for c in post["comments"]] == [("src/app.py", 4)]

    def _seed_jobs(self, db_session):
        pr, repo = _seed(db_session)
        older = ReviewJob(
            pull_request_id=pr.id,
            trigger="webhook",
            commit_sha=SHA_A,
            enqueued_at=utcnow_naive() - timedelta(minutes=2),
        )
        newer = ReviewJob(
            pull_request_id=pr.id,
            trigger="webhook",
            commit_sha=SHA_B,
            enqueued_at=utcnow_naive() - timedelta(minutes=1),
        )
        db_session.add_all([older, newer])
        db_session.commit()
        return pr, repo, older, newer

    def test_debounce_ignores_a_queued_row_missing_from_the_queue(
        self, db_session, monkeypatch
    ) -> None:
        pr, repo, older, newer = self._seed_jobs(db_session)
        monkeypatch.setattr("ido.review.incremental.queued_in_redis", lambda jid, **_: False)
        llm = FakeLLM([_resp()])
        gh = FakeGitHubClient(pull=_pull(SHA_B), files=FILES_B)
        monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(llm))
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)
        from ido.review.jobs import run_review_job

        run_review_job(str(older.id))
        assert len(llm.calls) == 1  # reviewed: the newer row will never run

        # a RUNNING newer job is trusted without the queue check
        older2 = ReviewJob(
            pull_request_id=pr.id,
            trigger="webhook",
            commit_sha=SHA_A,
            enqueued_at=utcnow_naive() - timedelta(minutes=3),
        )
        db_session.add(older2)
        newer.status = JobStatus.running.value
        db_session.commit()
        run_review_job(str(older2.id))
        assert len(llm.calls) == 1

    def test_dead_newer_job_requeues_the_latest_head_once(self, db_session, monkeypatch) -> None:
        pr, repo, older, newer = self._seed_jobs(db_session)
        monkeypatch.setattr("ido.review.incremental.queued_in_redis", lambda jid, **_: True)
        monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(FakeLLM([])))
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: FakeGitHubClient())
        queued: list[str] = []
        monkeypatch.setattr("ido.queue.enqueue.enqueue_review_job", lambda jid: queued.append(jid))
        monkeypatch.setattr("ido.review.jobs._post_failure_note", lambda s, j: None)
        from types import SimpleNamespace

        from ido.review.jobs import on_review_job_death, run_review_job

        run_review_job(str(older.id))  # closes in favour of `newer`
        dead = SimpleNamespace(args=[str(newer.id)])
        on_review_job_death(dead, None, RuntimeError, RuntimeError("boom"), None)
        on_review_job_death(dead, None, RuntimeError, RuntimeError("boom"), None)
        db_session.expire_all()
        assert len(queued) == 1
        retry = db_session.get(ReviewJob, uuid.UUID(queued[0]))
        assert retry.trigger == "retry" and retry.pull_request_id == pr.id

    def test_forced_collapse_needs_a_recent_job_really_in_the_queue(
        self, db_session, monkeypatch
    ) -> None:
        from ido.fixes.commands import parse_command
        from ido.fixes.service import handle_fix_command

        monkeypatch.setattr("ido.fixes.service.enqueue_review_job", lambda job_id: "rq")
        pr, repo = _seed(db_session)
        gh = FakeGitHubClient(pull=_pull(SHA_A), files=FILES_A)
        gh._permissions["boss"] = "write"
        cmd = parse_command("/ido review")
        assert cmd is not None
        lost = ReviewJob(pull_request_id=pr.id, trigger="manual", commit_sha=SHA_A)
        db_session.add(lost)
        db_session.commit()

        monkeypatch.setattr("ido.review.incremental.queued_in_redis", lambda jid, **_: False)
        out = handle_fix_command(
            db_session, gh, command=cmd, repository=repo, pr=pr, commenter="boss"
        )
        assert out["job_id"] != str(lost.id) and "collapsed" not in out

        old = ReviewJob(
            pull_request_id=pr.id,
            trigger="manual",
            commit_sha=SHA_A,
            enqueued_at=utcnow_naive() - timedelta(hours=2),
        )
        db_session.add(old)
        db_session.commit()
        monkeypatch.setattr(
            "ido.review.incremental.queued_in_redis", lambda jid, **_: str(jid) == str(old.id)
        )
        out = handle_fix_command(
            db_session, gh, command=cmd, repository=repo, pr=pr, commenter="boss"
        )
        assert out["job_id"] != str(old.id)  # too old to collapse into

    def test_enqueue_failure_marks_the_job_failed(self, db_session, monkeypatch) -> None:
        from ido.fixes.commands import parse_command
        from ido.fixes.service import handle_fix_command

        def down(job_id):
            raise ConnectionError("redis down")

        monkeypatch.setattr("ido.fixes.service.enqueue_review_job", down)
        pr, repo = _seed(db_session)
        gh = FakeGitHubClient(pull=_pull(SHA_A), files=FILES_A)
        cmd = parse_command("/ido review")
        assert cmd is not None
        with pytest.raises(ConnectionError):
            handle_fix_command(db_session, gh, command=cmd, repository=repo, pr=pr, commenter="x")
        job = db_session.scalar(select(ReviewJob))
        assert job.status == JobStatus.failed.value


def test_queued_in_redis_is_false_when_redis_is_unreachable() -> None:
    from ido.review.incremental import queued_in_redis

    assert queued_in_redis(uuid.uuid4()) is False


class TestOutcomeObservation:
    """#18's acceptance tracking runs after a review: incremental posted reviews
    observe outcomes; debounced and skipped jobs judge nothing."""

    def test_only_posted_reviews_observe_outcomes(self, db_session, monkeypatch) -> None:
        import ido.outcomes as outcomes
        from ido.review.jobs import run_review_job

        real = outcomes.observe_after_review
        seen: list[tuple[str, dict]] = []

        def spy(session, github, *, job_id, **kw):
            counts = real(session, github, job_id=job_id, **kw)
            seen.append((str(job_id), counts))
            return counts

        monkeypatch.setattr(outcomes, "observe_after_review", spy)
        monkeypatch.setattr("ido.review.incremental.queued_in_redis", lambda jid, **_: True)
        pr, repo = _seed(db_session)
        state: dict = {}
        monkeypatch.setattr(
            "ido.review.jobs.build_router", lambda: ModelRouter.single(state["llm"])
        )
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: state["gh"])

        def job(sha: str, minutes_ago: int) -> ReviewJob:
            j = ReviewJob(
                pull_request_id=pr.id,
                trigger="webhook",
                commit_sha=sha,
                enqueued_at=utcnow_naive() - timedelta(minutes=minutes_ago),
            )
            db_session.add(j)
            db_session.commit()
            return j

        compares = {f"{SHA_A}...{SHA_B}": COMPARE_A_B}
        # push 1 (full): posts the import finding
        state.update(
            llm=FakeLLM([_resp(UNUSED_IMPORT)]),
            gh=FakeGitHubClient(pull=_pull(SHA_A), files=FILES_A, compares=compares),
        )
        first = job(SHA_A, 10)
        run_review_job(str(first.id))

        # push 2 arrives twice (same head): the first to start reviews incrementally,
        # the duplicate finds the head reviewed and skips without an AI call
        # (review of PR #47: same-head jobs are decided by start order, not enqueue order)
        state.update(
            llm=FakeLLM([_resp(NONE_DEREF)]),
            gh=FakeGitHubClient(pull=_pull(SHA_B), files=FILES_B, compares=compares),
        )
        debounced = job(SHA_B, 5)
        newest = job(SHA_B, 4)
        run_review_job(str(debounced.id))
        run_review_job(str(newest.id))

        # the same head again: skipped without an AI call
        again = job(SHA_B, 1)
        run_review_job(str(again.id))

        by_job = dict(seen)
        db_session.expire_all()
        inc = db_session.scalar(select(Review).where(Review.review_job_id == debounced.id))
        assert inc.models["incremental"]["mode"] == "incremental"
        assert inc.status == ReviewStatus.posted.value
        assert by_job[str(debounced.id)]["skipped"] == 0  # the incremental review judged
        assert by_job[str(newest.id)]["skipped"] == 1  # the duplicate judged nothing
        assert len(state["llm"].calls) == 1  # one model call for the head, not two
        assert by_job[str(again.id)]["skipped"] == 1  # a skipped review judges nothing


def test_requeue_with_redis_down_marks_the_job_failed(db_session, monkeypatch) -> None:
    from ido.review.incremental import requeue_superseded

    pr, repo = _seed(db_session)
    dead = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha=SHA_B)
    db_session.add(dead)
    db_session.flush()
    from ido.audit.service import audit

    audit(
        db_session, actor="t", action="job_deferred_to", entity_type="review_job", entity_id=dead.id
    )
    db_session.commit()

    def down(job_id):
        raise ConnectionError("redis down")

    monkeypatch.setattr("ido.queue.enqueue.enqueue_review_job", down)
    assert requeue_superseded(db_session, dead) is None
    new = db_session.scalar(select(ReviewJob).where(ReviewJob.trigger == "retry"))
    assert new is not None and new.status == JobStatus.failed.value


class TestSameHeadRace:
    """Red team (docs/BREAK_REPORT.md): two jobs of one PR on the SAME head,
    picked up by two workers at once (a duplicate delivery with a new GUID, a
    `/ido review` while the webhook review runs). Before the fix both called the
    model and both posted a review; now the one that started first reviews."""

    def _running(self, session, pr, *, started: timedelta, trigger: str = "webhook"):
        job = ReviewJob(
            pull_request_id=pr.id,
            trigger=trigger,
            commit_sha=SHA_A,
            enqueued_at=utcnow_naive() - timedelta(minutes=2),
            status=JobStatus.running.value,
            started_at=utcnow_naive() + started,
        )
        session.add(job)
        session.commit()
        return job

    def _queued(self, session, pr, trigger: str = "webhook"):
        job = ReviewJob(
            pull_request_id=pr.id,
            trigger=trigger,
            commit_sha=SHA_A,
            enqueued_at=utcnow_naive() - timedelta(minutes=1),
        )
        session.add(job)
        session.commit()
        return job

    def _wire(self, monkeypatch, llm):
        gh = FakeGitHubClient(pull=_pull(SHA_A), files=FILES_A)
        monkeypatch.setattr("ido.review.incremental.queued_in_redis", lambda jid, **_: False)
        monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(llm))
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)
        return gh

    def test_a_later_starter_defers_to_the_running_review(self, db_session, monkeypatch) -> None:
        from ido.review.jobs import run_review_job

        pr, _ = _seed(db_session)
        first = self._running(db_session, pr, started=timedelta(seconds=-30))
        dup = self._queued(db_session, pr)
        llm = FakeLLM([_resp(UNUSED_IMPORT)])
        gh = self._wire(monkeypatch, llm)

        run_review_job(str(dup.id))

        db_session.expire_all()
        assert llm.calls == []  # no second model call (no double charge)
        assert not [c for c in gh.calls if c["op"] == "post_review"]  # no second review posted
        assert db_session.get(ReviewJob, dup.id).status == JobStatus.succeeded.value
        marker = db_session.scalar(
            select(AuditEvent).where(
                AuditEvent.action == "job_deferred_to", AuditEvent.entity_id == str(first.id)
            )
        )
        assert marker is not None  # if `first` dies, the head is re-queued

    def test_queued_in_redis_same_head_job_does_not_make_the_starter_defer(
        self, db_session, monkeypatch
    ) -> None:
        """Review of PR #47: RQ reports the duplicate "started" while its row still
        says queued. The job that takes the start lock first must review; it used to
        defer to the duplicate, which then deferred back (head never reviewed)."""
        from ido.review.jobs import run_review_job

        pr, _ = _seed(db_session)
        older = ReviewJob(
            pull_request_id=pr.id,
            trigger="webhook",
            commit_sha=SHA_A,
            enqueued_at=utcnow_naive() - timedelta(minutes=5),
        )
        db_session.add(older)
        db_session.commit()
        newer = self._queued(db_session, pr)
        llm = FakeLLM([_resp(UNUSED_IMPORT)])
        gh = self._wire(monkeypatch, llm)
        monkeypatch.setattr("ido.review.incremental.queued_in_redis", lambda jid, **_: True)

        run_review_job(str(older.id))
        assert len(llm.calls) == 1  # reviewed: it did not defer to an unstarted job
        run_review_job(str(newer.id))
        assert len(llm.calls) == 1  # the duplicate costs no second model call
        assert len([c for c in gh.calls if c["op"] == "post_review"]) == 1

    def test_simultaneous_start_reviews_the_head_exactly_once(
        self, db_session, monkeypatch
    ) -> None:
        """Explicit interleaving: while job A is deciding, job B starts in another
        worker (thread). Without the start lock each deferred to the other."""
        import threading

        from ido.review import incremental
        from ido.review.jobs import run_review_job

        pr, _ = _seed(db_session)
        a = ReviewJob(
            pull_request_id=pr.id,
            trigger="webhook",
            commit_sha=SHA_A,
            enqueued_at=utcnow_naive() - timedelta(minutes=5),
        )
        db_session.add(a)
        db_session.commit()
        b = self._queued(db_session, pr)
        llm = FakeLLM(selector=lambda call: _resp(UNUSED_IMPORT))
        gh = self._wire(monkeypatch, llm)
        fired = threading.Event()
        errors: list[BaseException] = []

        def run_b() -> None:
            try:
                run_review_job(str(b.id))
            except BaseException as exc:  # noqa: BLE001 - surfaced below
                errors.append(exc)

        worker_b = threading.Thread(target=run_b)

        def b_starts_now() -> None:
            # A is mid-decision: B's worker picks up its job right now
            if fired.is_set():
                return
            fired.set()
            worker_b.start()
            worker_b.join(timeout=1.0)  # with the lock B waits; without it, B decides now

        real_running = incremental._running_same_head

        def running_hook(session, job, now):
            if job.id == a.id:
                b_starts_now()
            return real_running(session, job, now)

        def redis_hook(jid, **_) -> bool:
            b_starts_now()
            return True  # RQ says "started" for B

        monkeypatch.setattr(incremental, "_running_same_head", running_hook)
        monkeypatch.setattr(incremental, "queued_in_redis", redis_hook)

        run_review_job(str(a.id))
        worker_b.join(timeout=30)
        assert not worker_b.is_alive() and not errors
        assert fired.is_set()
        assert len(llm.calls) == 1  # the head was reviewed, once
        assert len([c for c in gh.calls if c["op"] == "post_review"]) == 1
        db_session.expire_all()
        statuses = {db_session.get(ReviewJob, j.id).status for j in (a, b)}
        assert statuses == {JobStatus.succeeded.value}

    def test_a_stale_running_row_does_not_block(self, db_session, monkeypatch) -> None:
        from ido.review.jobs import run_review_job

        pr, _ = _seed(db_session)
        self._running(db_session, pr, started=timedelta(hours=-2))  # dead worker's leftover
        job = self._queued(db_session, pr)
        llm = FakeLLM([_resp(UNUSED_IMPORT)])
        self._wire(monkeypatch, llm)
        run_review_job(str(job.id))
        assert len(llm.calls) == 1

    def test_a_forced_job_does_not_defer_to_a_push_review(self, db_session) -> None:
        from ido.review.incremental import superseded_by

        pr, _ = _seed(db_session)
        self._running(db_session, pr, started=timedelta(seconds=-10))
        forced = self._running(db_session, pr, started=timedelta(seconds=-5), trigger="manual")
        assert superseded_by(db_session, forced) is None

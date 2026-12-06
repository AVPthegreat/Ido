"""No repeat comments across pushes (verify/repeats.py), end to end.

Push 1 posts a finding. Push 2 (new head commit) raises the same claim again:
it must not be posted a second time, must be stored with a `repeat_of_open`
check, and the summary must list the earlier finding as still open. Once a
human resolves the earlier finding, the same claim is posted again.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ido.db.models import AuditEvent, Finding, GateCheck, Repository, ReviewJob
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from tests.integration.test_multi_pipeline import _make_llm
from tests.integration.test_pipeline_flow import FILES, LLM_RESPONSE, PULL, _seed

SHA_2 = "bbb222ccc333ddd444eee555fff666aaa111bbb2"

# push 2: two lines added above, so the same bug now sits two lines lower
FILES_SHIFTED = [
    {
        "filename": "src/retry.py",
        "status": "modified",
        "patch": """\
--- a/src/retry.py
+++ b/src/retry.py
@@ -1,4 +1,9 @@
+import time
+# retry helper module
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

SAME_CLAIM = LLM_RESPONSE["findings"][0]  # line 3, "Retry loop runs MAX_RETRIES + 1 times"

# the same bug, worded differently by a new model run, two lines lower
REWORDED_SHIFTED = {
    **SAME_CLAIM,
    "line_start": 6,
    "line_end": 6,
    "title": "Off-by-one: one extra attempt is made",
}

NEW_BUG = {
    "file_path": "src/retry.py",
    "line_start": 9,
    "line_end": 10,
    "category": "correctness",
    "severity": "high",
    "title": "Every exception is swallowed, hiding real failures",
    "description": "`except Exception: continue` hides real failures; the caller never sees them.",
    "evidence": ["except Exception:"],
    "suggested_fix": "Catch the specific transient error and re-raise on the last attempt.",
    "confidence": 0.9,
}


def _response(*findings: dict) -> dict:
    return {"findings": list(findings), "injection_flag": False, "summary": "review"}


def _push(db_session, pr, *, sha: str, files: list[dict], llm, **kw):
    """Run the pipeline for a new head commit of the same PR."""
    from ido.review.pipeline import run_pipeline

    pull = {**PULL, "head": {**PULL["head"], "sha": sha}}
    pr.head_sha = sha
    job = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha=sha)
    db_session.add(job)
    db_session.commit()
    gh = FakeGitHubClient(pull=pull, files=files)
    repo = db_session.get(Repository, pr.repository_id)
    result = run_pipeline(
        db_session, job=job, pull_request=pr, repository=repo, llm=llm, github=gh, **kw
    )
    post = next(c for c in gh.calls if c["op"] == "post_review")
    return result, post


def _first_push(db_session):
    from ido.review.pipeline import run_pipeline

    job, pr, repo = _seed(db_session)
    gh = FakeGitHubClient(pull=PULL, files=FILES)
    run_pipeline(
        db_session,
        job=job,
        pull_request=pr,
        repository=repo,
        llm=FakeLLM([_response(SAME_CLAIM)]),
        github=gh,
    )
    post = next(c for c in gh.calls if c["op"] == "post_review")
    assert len(post["comments"]) == 1
    first = db_session.scalar(select(Finding).where(Finding.comment_id.is_not(None)))
    assert first is not None
    return pr, first


class TestNoRepeatAcrossPushes:
    def test_same_claim_on_next_push_is_not_reposted(self, db_session) -> None:
        pr, first = _first_push(db_session)

        result, post = _push(
            db_session, pr, sha=SHA_2, files=FILES, llm=FakeLLM([_response(SAME_CLAIM)])
        )

        assert post["comments"] == []
        assert "No new findings on this commit." in post["body"]
        assert "Still open from earlier commits (1)" in post["body"]
        assert first.external_key in post["body"]
        assert "Ido found nothing worth your time" not in post["body"]
        # not counted as a "rejected candidate" in the PR summary
        assert "rejected or uncertain" not in post["body"]

        repeat = db_session.scalar(
            select(Finding).where(Finding.id != first.id).order_by(Finding.id.desc())
        )
        assert repeat.gate_status == "rejected"
        assert first.external_key in repeat.gate_reason["rejection"]
        check = db_session.scalar(
            select(GateCheck).where(
                GateCheck.finding_id == repeat.id, GateCheck.check_name == "repeat_of_open"
            )
        )
        assert check is not None and check.detail["matched_by"] == "title+evidence"
        actions = [a.action for a in db_session.scalars(select(AuditEvent))]
        assert "repeats_suppressed" in actions
        assert result.posted_inline == 0

    def test_same_claim_moved_by_new_lines_is_still_a_repeat(self, db_session) -> None:
        pr, first = _first_push(db_session)
        moved = {**SAME_CLAIM, "line_start": 6, "line_end": 6}

        _, post = _push(
            db_session, pr, sha=SHA_2, files=FILES_SHIFTED, llm=FakeLLM([_response(moved)])
        )

        assert post["comments"] == []
        assert first.external_key in post["body"]

    def test_reworded_claim_is_posted_when_in_doubt(self, db_session) -> None:
        """Same quote, different wording: not provably the same claim, so post."""
        pr, first = _first_push(db_session)

        _, post = _push(
            db_session,
            pr,
            sha=SHA_2,
            files=FILES_SHIFTED,
            llm=FakeLLM([_response(REWORDED_SHIFTED)]),
        )

        assert len(post["comments"]) == 1
        assert "Still open" not in post["body"]

    def test_lookup_failure_posts_as_before(self, db_session, monkeypatch) -> None:
        pr, first = _first_push(db_session)

        def boom(*a, **k):
            raise RuntimeError("db hiccup")

        monkeypatch.setattr("ido.verify.repeats.open_posted_findings", boom)
        _, post = _push(
            db_session, pr, sha=SHA_2, files=FILES, llm=FakeLLM([_response(SAME_CLAIM)])
        )

        assert len(post["comments"]) == 1

    def test_new_bug_is_still_posted_beside_the_repeat(self, db_session) -> None:
        pr, first = _first_push(db_session)

        _, post = _push(
            db_session,
            pr,
            sha=SHA_2,
            files=FILES,
            llm=FakeLLM([_response(SAME_CLAIM, {**NEW_BUG, "line_start": 6, "line_end": 7})]),
        )

        assert len(post["comments"]) == 1
        assert "swallowed" in post["comments"][0]["body"]
        assert "Still open from earlier commits (1)" in post["body"]

    def test_resolved_finding_that_comes_back_is_posted_again(self, db_session) -> None:
        from ido.resolution.service import apply_resolution

        pr, first = _first_push(db_session)
        apply_resolution(
            db_session,
            finding=first,
            action="RESOLVED",
            reason="Fixed the loop bound in the next commit.",
            actor="alice",
            via="api",
        )
        db_session.commit()

        _, post = _push(
            db_session, pr, sha=SHA_2, files=FILES, llm=FakeLLM([_response(SAME_CLAIM)])
        )

        assert len(post["comments"]) == 1
        assert "Still open" not in post["body"]

    def test_setting_off_posts_as_before(self, db_session, monkeypatch: pytest.MonkeyPatch) -> None:
        from ido.core.config import get_settings

        pr, first = _first_push(db_session)
        monkeypatch.setenv("IDO_REVIEW_SKIP_REPEATS", "false")
        get_settings.cache_clear()

        _, post = _push(
            db_session, pr, sha=SHA_2, files=FILES, llm=FakeLLM([_response(SAME_CLAIM)])
        )

        assert len(post["comments"]) == 1

    def test_same_commit_rerun_is_untouched(self, db_session) -> None:
        """A re-run at the same SHA is the duplicate-review guard's job, not this one."""
        from ido.verify.repeats import open_posted_findings

        pr, first = _first_push(db_session)
        assert (
            open_posted_findings(
                db_session, pull_request_id=pr.id, exclude_commit=PULL["head"]["sha"]
            )
            == []
        )
        assert len(open_posted_findings(db_session, pull_request_id=pr.id)) == 1


class TestNoRepeatMulti:
    def test_multi_skips_repeat_before_the_verifier(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("IDO_PIPELINE", "multi")
        from ido.core.config import get_settings
        from ido.review.pipeline import run_pipeline

        get_settings.cache_clear()
        job, pr, repo = _seed(db_session)
        gh = FakeGitHubClient(pull=PULL, files=FILES)
        run_pipeline(
            db_session, job=job, pull_request=pr, repository=repo, llm=_make_llm(), github=gh
        )
        first_post = next(c for c in gh.calls if c["op"] == "post_review")
        assert len(first_post["comments"]) == 1

        llm2 = _make_llm()
        _, post = _push(db_session, pr, sha=SHA_2, files=FILES, llm=llm2)

        assert post["comments"] == []
        assert "Still open from earlier commits (1)" in post["body"]
        # the repeat never reached G2: the verifier saw at most the weak finding
        verifier_users = [c["user"] for c in llm2.calls if "VerifierAgent" in c["system"]]
        assert all("Retry loop runs MAX_RETRIES" not in u for u in verifier_users)

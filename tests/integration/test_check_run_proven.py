"""The check run is edited after the deferred proof job (APPROVAL P0-5 + P0-1).

"Ido: 2 issues (2 high)" becomes "Ido: 2 issues, 2 proven" on the SAME check
run: one PATCH of the output only. Never a new check run, never a re-run,
never a conclusion change.
"""

from __future__ import annotations

import json

import httpx
from sqlalchemy import select

from ido.db.models import AuditEvent, ReviewJob
from ido.github.client import GitHubClient, GitHubError
from ido.github.fake import FakeGitHubClient
from ido.proof import jobs
from ido.review.check_run import (
    proven_summary,
    proven_title,
    publish_check_run,
    update_check_run_with_proofs,
)
from tests.integration.test_proof_deferred import (
    HEAD,
    _actions,
    _gated,
    _github,
    _posted_review,
    _proof_llm,
    _scripted_sandbox,
    _settings,
)


def _publish(
    session,
    gh: FakeGitHubClient,
    review,
    gated,
    fail_on: str = "high",
    incomplete: bool = False,
) -> dict | None:
    job = session.get(ReviewJob, review.review_job_id)
    return publish_check_run(
        session,
        gh,
        job=job,
        repo_full_name="org/calc",
        head_sha=HEAD,
        postable=gated,
        receipt=None,
        enabled=True,
        fail_on=fail_on,
        incomplete=incomplete,
        review=review,
    )


def _run(session, gh, review) -> dict:
    return jobs.run_proof_job_with(
        session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
    )


def _ops(gh: FakeGitHubClient, op: str) -> list[dict]:
    return [c for c in gh.calls if c["op"] == op]


def test_titles_and_summary() -> None:
    assert proven_title(1, 1) == "Ido: 1 issue, 1 proven"
    assert proven_title(3, 0) == "Ido: 3 issues, 0 proven"
    assert proven_title(2, 1, incomplete=True) == "Ido: review incomplete, 2 issues, 1 proven"
    assert proven_summary("table", proven=2, tried=3).startswith("**Proof tests: 2 of 3 proven.**")
    assert proven_summary("table", proven=2, tried=3).endswith("\n\ntable")
    assert "0 of 1 proven" in proven_summary("", proven=0, tried=1)


def test_proof_job_edits_the_same_check_run(db_session, monkeypatch, proof_queue) -> None:
    _scripted_sandbox(monkeypatch)
    gated = [_gated(0), _gated(1)]
    gh = _github()
    review = _posted_review(db_session, gh, gated)
    assert _publish(db_session, gh, review, gated) == {"id": 77777777}
    rec = review.models["check_run"]
    assert rec["id"] == 77777777 and rec["total"] == 2 and rec["conclusion"] == "failure"
    assert rec["title"] == "Ido: 2 issues (2 high)"
    assert review.models["proof"]["state"] == "queued"  # the proof record is kept

    meta = _run(db_session, gh, review)
    assert meta["state"] == "done" and meta["proven"] == 2
    assert meta["check_run_updated"] is True
    # one create, one update of the same id, output only
    assert len(_ops(gh, "create_check_run")) == 1
    [upd] = _ops(gh, "update_check_run")
    assert upd["id"] == 77777777 and set(upd) == {"op", "repo", "id", "output"}
    assert upd["output"]["title"] == "Ido: 2 issues, 2 proven"
    run = gh.check_runs_created[77777777]
    assert run["conclusion"] == "failure" and run["status"] == "completed"
    assert run["output"]["summary"].startswith("**Proof tests: 2 of 2 proven.**")
    assert "| Severity | Count |" in run["output"]["summary"]  # the original summary stays
    db_session.refresh(review)
    assert review.models["check_run"]["proven"] == 2
    assert review.models["proof"]["state"] == "done"
    assert "check_run_updated" in _actions(db_session)

    # a re-run of the job is idempotent: nothing more is sent
    _run(db_session, gh, review)
    assert len(_ops(gh, "update_check_run")) == 1
    assert (
        update_check_run_with_proofs(
            db_session, gh, review=review, repo_full_name="org/calc", proven=2, tried=2
        )
        is False
    )
    assert len(_ops(gh, "update_check_run")) == 1


def test_none_proven_keeps_the_conclusion(db_session, monkeypatch, proof_queue) -> None:
    _scripted_sandbox(monkeypatch, head="passed")  # the test passes on the head: not proven
    gated = [_gated(0)]
    gh = _github()
    review = _posted_review(db_session, gh, gated)
    _publish(db_session, gh, review, gated, fail_on="critical")
    assert gh.check_runs_created[77777777]["conclusion"] == "neutral"
    meta = _run(db_session, gh, review)
    assert meta["proven"] == 0 and meta["check_run_updated"] is True
    run = gh.check_runs_created[77777777]
    assert run["output"]["title"] == "Ido: 1 issue, 0 proven"
    assert run["conclusion"] == "neutral"  # never flipped to success


def test_incomplete_review_stays_failure_and_says_so(db_session, monkeypatch, proof_queue) -> None:
    """Integration (#47 + #48): an incomplete review concludes `failure` even when
    its only finding is below IDO_CHECK_RUN_FAIL_ON, and the proof edit neither
    changes that conclusion nor drops "review incomplete" from the title."""
    _scripted_sandbox(monkeypatch)
    gated = [_gated(0)]
    gh = _github()
    review = _posted_review(db_session, gh, gated)
    _publish(db_session, gh, review, gated, fail_on="critical", incomplete=True)
    run = gh.check_runs_created[77777777]
    assert run["conclusion"] == "failure"
    assert run["output"]["title"].startswith("Ido: review incomplete")
    assert review.models["check_run"]["incomplete"] is True
    meta = _run(db_session, gh, review)
    assert meta["proven"] == 1 and meta["check_run_updated"] is True
    [upd] = _ops(gh, "update_check_run")
    assert set(upd) == {"op", "repo", "id", "output"}  # never a conclusion
    run = gh.check_runs_created[77777777]
    assert run["output"]["title"] == "Ido: review incomplete, 1 issue, 1 proven"
    assert run["conclusion"] == "failure"


def test_no_check_run_published_means_no_edit(db_session, monkeypatch, proof_queue) -> None:
    _scripted_sandbox(monkeypatch)
    gh = _github()
    review = _posted_review(db_session, gh, [_gated(0)])
    meta = _run(db_session, gh, review)
    assert meta["state"] == "done" and meta["check_run_updated"] is False
    assert _ops(gh, "update_check_run") == []


def test_failed_edit_is_audited_and_the_job_finishes(db_session, monkeypatch, proof_queue) -> None:
    _scripted_sandbox(monkeypatch)
    gated = [_gated(0)]
    gh = _github()
    gh._check_run_update_error = GitHubError(403, "Resource not accessible")
    review = _posted_review(db_session, gh, gated)
    _publish(db_session, gh, review, gated)
    meta = _run(db_session, gh, review)
    assert meta["state"] == "done" and meta["proven"] == 1
    assert meta["check_run_updated"] is False and meta["summary_updated"] is True
    ev = db_session.scalars(
        select(AuditEvent).where(AuditEvent.action == "check_run_update_failed")
    ).one()
    assert "403" in ev.payload["error"]
    assert gh.check_runs_created[77777777]["output"]["title"] == "Ido: 1 issue (1 high)"


def test_client_patch_sends_output_only() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["method"] = request.method
        seen["path"] = request.url.path
        seen["json"] = json.loads(request.content)
        return httpx.Response(200, json={"id": 5, "conclusion": "failure"})

    gh = GitHubClient(
        pat_token="t",
        base_url="https://fake.local",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    out = gh.update_check_run("o/r", 5, output={"title": "Ido: 1 issue, 1 proven", "summary": "s"})
    assert out["id"] == 5
    assert seen["method"] == "PATCH" and seen["path"] == "/repos/o/r/check-runs/5"
    assert seen["json"] == {"output": {"title": "Ido: 1 issue, 1 proven", "summary": "s"}}

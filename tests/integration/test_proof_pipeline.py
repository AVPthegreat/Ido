"""Proof-carrying findings inside the real review pipelines (multi and single).

The fixture PR (test_pipeline_flow) adds a retry loop that runs
MAX_RETRIES + 1 times. With proof switched on, the high finding is posted
as PROVEN (the fixture test defines a nested function, so it is outside the
postable grammar and only its failure output is shown); with proof off
nothing changes.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ido.db.models import AuditEvent, Finding, Review
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from ido.proof.sandbox import jail_probe
from ido.repo_config import RepoConfig
from tests.integration.test_multi_pipeline import _make_llm
from tests.integration.test_pipeline_flow import FILES, LLM_RESPONSE, PULL, _seed

HEAD = PULL["head"]["sha"]
BASE = PULL["base"]["sha"]
# the base commit (control run): the same helper without the off-by-one
RETRY_BASE = """\
MAX_RETRIES = 3
def run(task):
    for i in range(0, MAX_RETRIES):
        try:
            return task()
        except Exception:
            continue
"""
RETRY_HEAD = """\
MAX_RETRIES = 3
# helper below
def run(task):
    for i in range(0, MAX_RETRIES + 1):
        try:
            return task()
        except Exception:
            continue
"""
PROOF_TEST = """\
from retry import MAX_RETRIES, run


def test_run_makes_at_most_max_retries_attempts():
    calls = []

    def task():
        calls.append(1)
        raise ValueError("boom")

    run(task)
    assert len(calls) == MAX_RETRIES
"""
PROOF_RESPONSE = {
    "can_prove": True,
    "language": "python",
    "test_code": PROOF_TEST,
    "expected_exception": "AssertionError",
    "explanation": "counts attempts of a task that always fails",
}

JAIL_PROBLEM = jail_probe(True)
requires_jail = pytest.mark.skipif(bool(JAIL_PROBLEM), reason=f"jail unavailable: {JAIL_PROBLEM}")


def _with_proof(llm: FakeLLM) -> FakeLLM:
    inner = llm.selector
    assert inner is not None

    def selector(call: dict) -> dict | str:
        if "ProofAgent" in call["system"]:
            return PROOF_RESPONSE
        return inner(call)

    llm.selector = selector
    return llm


def _run(db_session, monkeypatch, *, pipeline: str, llm: FakeLLM, proof: bool, opt_in: bool):
    monkeypatch.setenv("IDO_PIPELINE", pipeline)
    monkeypatch.setenv("IDO_PROOF_ENABLED", "true" if proof else "false")
    monkeypatch.setenv("IDO_PROOF_TIMEOUT_SECONDS", "30")
    from ido.core.config import get_settings
    from ido.review.pipeline import run_pipeline

    get_settings.cache_clear()
    job, pr, repo = _seed(db_session)
    gh = FakeGitHubClient(
        pull=PULL,
        files=FILES,
        file_contents={f"src/retry.py@{HEAD}": RETRY_HEAD, f"src/retry.py@{BASE}": RETRY_BASE},
    )
    result = run_pipeline(
        db_session,
        job=job,
        pull_request=pr,
        repository=repo,
        llm=llm,
        github=gh,
        repo_config=RepoConfig(proof=opt_in),
    )
    return result, gh


def _posted_bodies(gh: FakeGitHubClient) -> list[str]:
    posts = [c for c in gh.calls if c["op"] == "post_review"]
    assert len(posts) == 1
    return [c["body"] for c in posts[0]["comments"]] + [posts[0]["body"]]


def _live_bodies(gh: FakeGitHubClient) -> list[str]:
    """The inline comments as they read on the PR now (after any edit)."""
    return [c["body"] for comments in gh.review_comments.values() for c in comments]


def _release(db_session, gh: FakeGitHubClient, llm: FakeLLM, proof_queue: list[str]) -> dict:
    """Run the held proof job(s) of the review."""
    from ido.proof.jobs import run_proof_job_with

    assert len(proof_queue) == 1
    return run_proof_job_with(db_session, review_id=proof_queue[0], github=gh, client=llm)


@requires_jail
class TestProofInPipelines:
    def test_multi_posts_first_then_the_held_proof_job_edits_the_comment(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        llm = _with_proof(_make_llm())
        result, gh = _run(
            db_session, monkeypatch, pipeline="multi", llm=llm, proof=True, opt_in=True
        )
        # the review is posted while the proof job is held: no proof ran yet
        assert result.posted
        bodies = _posted_bodies(gh)
        inline, summary = bodies[:-1], bodies[-1]
        assert not any("PROVEN" in b for b in bodies)
        assert "Proof tests for 1 serious finding(s) are running" in summary
        assert not any("ProofAgent" in c["system"] for c in llm.calls)
        assert [c for c in gh.calls if c["op"] == "get_tarball"] == []
        review = db_session.scalar(select(Review))
        assert review is not None and proof_queue == [str(review.id)]
        assert review.models["proof"]["state"] == "queued"
        assert db_session.scalar(select(Finding).where(Finding.proof_status.is_not(None))) is None
        actions = [e.action for e in db_session.scalars(select(AuditEvent))]
        assert actions.index("review_posted") < actions.index("proof_job_queued")
        assert "finding_proof" not in actions

        # release the job: the posted comment is edited in place to PROVEN
        meta = _release(db_session, gh, llm, proof_queue)
        assert meta["state"] == "done", meta
        assert meta["proven"] == 1 and meta["comments_edited"] == 1
        edits = [c for c in gh.calls if c["op"] == "update_review_comment"]
        assert len(edits) == 1
        proven = [b for b in _live_bodies(gh) if "✅ PROVEN" in b]
        assert len(proven) == 1
        # the original comment is kept: the proof is added to it
        original = next(b for b in inline if b.split("\n", 1)[1] in proven[0])
        assert original
        # the test defines a nested function: outside the postable grammar, so
        # it is proven (it ran in the jail) but only its failure output is shown
        assert "def test_run_makes_at_most_max_retries_attempts" not in proven[0]
        assert "Failure output:" in proven[0]
        assert "test_run_makes_at_most_max_retries_attempts: AssertionError" in proven[0]
        assert "docker run" not in proven[0]
        # control run: the base commit was fetched and the test passed there
        assert [c["ref"] for c in gh.calls if c["op"] == "get_tarball"] == [HEAD, BASE]
        row = db_session.scalar(select(Finding).where(Finding.proof_status == "proven"))
        assert row is not None and row.severity == "high"
        db_session.refresh(review)
        assert review.models["proof"]["proven"] == 1
        actions = [e.action for e in db_session.scalars(select(AuditEvent))]
        assert actions.index("review_posted") < actions.index("finding_proof")
        assert "proof_comment_updated" in actions and "proof_stage_completed" in actions
        assert sum(1 for c in llm.calls if "ProofAgent" in c["system"]) == 1
        # a second run of the same job is a no-op
        again = _release(db_session, gh, llm, proof_queue)
        assert again["state"] == "done"
        assert len([c for c in gh.calls if c["op"] == "update_review_comment"]) == 1

    def test_single_posts_first_then_the_proof_job_edits(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        llm = FakeLLM([LLM_RESPONSE, PROOF_RESPONSE])
        result, gh = _run(
            db_session, monkeypatch, pipeline="single", llm=llm, proof=True, opt_in=True
        )
        assert result.posted
        assert not any("PROVEN" in b for b in _posted_bodies(gh))
        assert not db_session.scalar(select(Finding).where(Finding.proof_status == "proven"))
        _release(db_session, gh, llm, proof_queue)
        assert any("✅ PROVEN" in b for b in _live_bodies(gh))
        assert db_session.scalar(select(Finding).where(Finding.proof_status == "proven"))


class TestProofOffChangesNothing:
    @pytest.mark.parametrize(("proof", "opt_in"), [(False, True), (True, False)])
    def test_no_proof_call_and_no_badge(
        self, db_session, monkeypatch, proof, opt_in, proof_queue
    ) -> None:
        llm = _with_proof(_make_llm())
        result, gh = _run(
            db_session, monkeypatch, pipeline="multi", llm=llm, proof=proof, opt_in=opt_in
        )
        assert result.posted
        assert not any("ProofAgent" in c["system"] for c in llm.calls)
        assert not any("PROVEN" in b or "Proof tests" in b for b in _posted_bodies(gh))
        assert db_session.scalar(select(Finding).where(Finding.proof_status.is_not(None))) is None
        review = db_session.scalar(select(Review))
        assert review is not None and "proof" not in review.models
        assert proof_queue == []


@pytest.mark.parametrize("pipeline", ["single", "multi"])
def test_a_posting_review_never_runs_the_proof_stage_inline(
    db_session, monkeypatch, proof_queue, pipeline
) -> None:
    def boom(session, **kw):  # noqa: ANN001, ANN003, ANN202
        raise AssertionError("the proof stage ran before or during the review")

    monkeypatch.setattr("ido.proof.stage.run_proof_stage", boom)
    llm = FakeLLM([LLM_RESPONSE]) if pipeline == "single" else _make_llm()
    result, _ = _run(db_session, monkeypatch, pipeline=pipeline, llm=llm, proof=True, opt_in=True)
    assert result.posted
    assert len(proof_queue) == 1


def test_the_queued_job_carries_the_head_and_base(db_session, monkeypatch, proof_queue) -> None:
    _run(db_session, monkeypatch, pipeline="multi", llm=_make_llm(), proof=True, opt_in=True)
    review = db_session.scalar(select(Review))
    assert review is not None
    meta = review.models["proof"]
    assert meta["head_sha"] == HEAD and meta["base_sha"] == BASE
    assert meta["candidates"] == 1 and len(meta["keys"]) == 1


def test_review_local_still_proves_inline_with_the_deadline_and_base(
    db_session, monkeypatch, proof_queue
) -> None:
    """A review that posts nothing (review-local, the bench) has no comment
    to wait on: the proof stage runs in it, with the deadline and the base."""
    seen: dict = {}

    def fake_stage(session, **kw):  # noqa: ANN001, ANN003, ANN202
        seen.update(kw)
        return {"enabled": False}

    monkeypatch.setattr("ido.proof.stage.run_proof_stage", fake_stage)
    monkeypatch.setenv("IDO_PIPELINE", "single")
    monkeypatch.setenv("IDO_PROOF_ENABLED", "true")
    from ido.core.config import get_settings
    from ido.review.pipeline import run_pipeline

    get_settings.cache_clear()
    job, pr, repo = _seed(db_session)
    gh = FakeGitHubClient(pull=PULL, files=FILES)
    run_pipeline(
        db_session,
        job=job,
        pull_request=pr,
        repository=repo,
        llm=FakeLLM([LLM_RESPONSE]),
        github=gh,
        post=False,
        repo_config=RepoConfig(proof=True),
    )
    assert callable(seen.get("time_left"))
    assert 0 < seen["time_left"]() <= 3600
    assert seen["base_sha"] == BASE
    assert proof_queue == []

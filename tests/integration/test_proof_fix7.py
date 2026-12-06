"""Hardening the deferred proof job (fix 7, 6 Dec 2026).

1. Proof jobs run on their own `proof` queue; a review worker never takes one.
2. IDO_PAUSED cancels a queued proof job: nothing spent, nothing edited.
3. queued -> running is a compare-and-set: a second run does nothing, and a
   "running" row older than budget + grace counts as failed.
4. The time budget counts the download, the index build and each model call
   (at its timeout); out of time = stop, the rest stay untouched.
5. A PR with newer commits: the comment says "PROVEN on commit <sha>".
6. The summary's "proofs are running" line becomes the final count.
"""

from __future__ import annotations

import sys
import types

import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.orm import sessionmaker

from ido.core.config import Settings
from ido.db.models import AuditEvent, Finding, Review
from ido.github.client import GitHubError
from ido.proof import jobs
from ido.review.poster import (
    PROOF_MARKER,
    format_summary,
    proofs_final_line,
    with_proof_result,
    with_proofs_final,
)
from tests.integration.test_proof_deferred import (
    HEAD,
    _bodies,
    _gated,
    _github,
    _posted_review,
    _proof_llm,
    _scripted_sandbox,
    _settings,
)

NEWER = "deadbeef" * 5


def _actions(session) -> list[str]:
    return [e.action for e in session.scalars(select(AuditEvent))]


def _summary(gh, review: Review) -> str:
    return gh.review_bodies[int(review.comment_id)]


class _Clock:
    """A monotonic clock the test moves forward by hand."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


# --- 1. a separate proof queue ------------------------------------------------


class TestProofQueue:
    def test_default_queue_is_proof_and_not_a_worker_default(self) -> None:
        s = Settings()
        assert s.proof_queue == "proof" and jobs.proof_queue_name(s) == "proof"
        assert jobs.proof_queue_name(Settings(proof_queue="")) == "proof"
        review_worker_queues = [q.strip() for q in s.worker_queues.split(",")]
        assert "proof" not in review_worker_queues  # a review worker never takes proofs

    def test_explicit_queue_is_honoured(self) -> None:
        assert jobs.proof_queue_name(Settings(proof_queue=" slow-proofs ")) == "slow-proofs"

    def test_enqueue_goes_to_the_proof_queue(self, monkeypatch) -> None:
        used: dict = {}

        class FakeQueue:
            def __init__(self, name: str, connection: object) -> None:
                used["name"] = name

            def enqueue(self, fn: str, *args: object, **kw: object) -> object:
                used.update(fn=fn, args=args, **kw)
                return types.SimpleNamespace(id=kw["job_id"])

        monkeypatch.setitem(sys.modules, "rq", types.SimpleNamespace(Queue=FakeQueue))
        monkeypatch.setitem(
            sys.modules,
            "redis",
            types.SimpleNamespace(Redis=types.SimpleNamespace(from_url=lambda url: object())),
        )
        assert jobs._enqueue_rq("7") == "proof-7"
        assert used["name"] == "proof" and used["fn"] == "ido.proof.jobs.run_proof_job"
        assert used["job_timeout"] == int(jobs.job_budget(Settings())) + 120


# --- 2. paused ---------------------------------------------------------------


class TestPaused:
    def test_paused_cancels_spends_nothing_edits_only_the_summary(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        runs = _scripted_sandbox(monkeypatch)
        gh = _github()
        llm = _proof_llm()
        review = _posted_review(db_session, gh, [_gated(0), _gated(1)])
        calls_before = len(gh.calls)
        comments_before = _bodies(gh)
        meta = jobs.run_proof_job_with(
            db_session,
            review_id=review.id,
            github=gh,
            client=llm,
            settings=_settings(paused=True),
        )
        assert meta["state"] == "cancelled" and "paused" in meta["reason"]
        assert llm.calls == [] and runs == []
        # the one GitHub call: the summary says cancelled, not "running" forever
        assert [c["op"] for c in gh.calls[calls_before:]] == ["update_review"]
        assert _bodies(gh) == comments_before
        summary = _summary(gh, review)
        assert "are running" not in summary
        assert "Proof tests were cancelled (the server is paused)" in summary
        assert {r.proof_status for r in db_session.scalars(select(Finding))} == {None}
        assert "proof_job_skipped_paused" in _actions(db_session)
        # unpausing later does not resurrect it: cancelled is final
        again = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=llm, settings=_settings()
        )
        assert again["state"] == "cancelled" and llm.calls == []
        assert [c["op"] for c in gh.calls[calls_before:]] == ["update_review"]  # no 2nd edit

    def test_rq_entrypoint_paused_builds_no_model_client(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        monkeypatch.setenv("IDO_PAUSED", "true")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        built: list[str] = []

        def no_router(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            built.append("router")
            raise AssertionError("a paused proof job must not build a model router")

        def github_client(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            built.append("github")
            return gh

        monkeypatch.setattr("ido.review.jobs.build_github_client", github_client)
        monkeypatch.setattr("ido.llm.router.build_router", no_router)
        jobs.run_proof_job(str(review.id))
        db_session.expire_all()
        fresh = db_session.get(Review, review.id)
        assert fresh is not None and fresh.models["proof"]["state"] == "cancelled"
        assert built == ["github"]  # for the summary line only
        assert "Proof tests were cancelled (the server is paused)" in _summary(gh, review)
        assert "are running" not in fresh.summary
        get_settings.cache_clear()

    def test_switched_off_says_cancelled(self, db_session, monkeypatch, proof_queue) -> None:
        gh = _github()
        llm = _proof_llm()
        review = _posted_review(db_session, gh, [_gated(0)])
        meta = jobs.run_proof_job_with(
            db_session,
            review_id=review.id,
            github=gh,
            client=llm,
            settings=_settings(proof_enabled=False),
        )
        assert meta["state"] == "cancelled" and llm.calls == []
        assert "Proof tests were cancelled (proof is switched off)" in _summary(gh, review)


# --- 3. one run per review ---------------------------------------------------


class TestAtomicClaim:
    def test_second_run_of_the_same_review_does_nothing(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        runs = _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        first = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert first["state"] == "done" and first["proven"] == 1
        n_runs, n_calls = len(runs), len(gh.calls)
        llm = _proof_llm()
        second = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=llm, settings=_settings()
        )
        assert second["state"] == "done" and llm.calls == []
        assert len(runs) == n_runs and len(gh.calls) == n_calls

    def test_claim_lost_to_another_worker_does_nothing(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        """Both runs read "queued"; the other worker's UPDATE lands first."""
        runs = _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        other = sessionmaker(bind=db_session.get_bind(), expire_on_commit=False)()
        real = jobs._transition

        def racing(session, review, *, expect, meta):  # noqa: ANN001, ANN202
            if meta.get("state") == "running":
                row = other.get(Review, review.id)
                assert row is not None
                proof = {**row.models["proof"], "state": "running", "started_at": 1e12}
                row.models = {**row.models, "proof": proof}
                other.commit()
            return real(session, review, expect=expect, meta=meta)

        monkeypatch.setattr(jobs, "_transition", racing)
        llm = _proof_llm()
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=llm, settings=_settings()
        )
        other.close()
        assert meta["state"] == "running" and meta["started_at"] == 1e12
        assert llm.calls == [] and runs == []

    def test_transition_is_a_single_conditional_update(self) -> None:
        stmt = (
            jobs.update(Review)
            .where(Review.id == 1, Review.models[("proof", "state")].as_string() == "queued")
            .values(models={})
        )
        pg = str(stmt.compile(dialect=postgresql.dialect()))
        lite = str(stmt.compile(dialect=sqlite.dialect()))
        assert pg.startswith("UPDATE reviews SET models") and "#>>" in pg
        assert "JSON_EXTRACT" in lite.upper()

    def test_stale_running_row_counts_as_failed(self, db_session, monkeypatch, proof_queue) -> None:
        runs = _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        s = _settings()
        proof = {**review.models["proof"], "state": "running", "started_at": 1000.0}
        review.models = {**review.models, "proof": proof}
        db_session.commit()
        # still inside budget + grace: a live worker owns it, leave it alone
        fresh = jobs.run_proof_job_with(
            db_session,
            review_id=review.id,
            github=gh,
            client=_proof_llm(),
            settings=s,
            wall=lambda: 1000.0 + jobs.stale_after(s) - 1,
        )
        assert fresh["state"] == "running"
        # past it: the worker died, the job is failed (never stuck), nothing re-run
        meta = jobs.run_proof_job_with(
            db_session,
            review_id=review.id,
            github=gh,
            client=_proof_llm(),
            settings=s,
            wall=lambda: 1000.0 + jobs.stale_after(s) + 1,
        )
        assert meta["state"] == "failed" and "stale" in meta["error"]
        assert runs == [] and "proof_job_failed" in _actions(db_session)
        assert "did not finish" in _summary(gh, review)
        assert db_session.scalar(select(Finding)).proof_status is None  # type: ignore[union-attr]

    def test_is_stale(self) -> None:
        s = _settings(proof_job_budget_seconds=300.0)
        assert jobs.stale_after(s) == 300.0 + jobs.STALE_GRACE_S
        assert not jobs.is_stale({"state": "queued"}, s, 1e9)
        assert not jobs.is_stale({"state": "running", "started_at": 100.0}, s, 200.0)
        assert jobs.is_stale({"state": "running", "started_at": 100.0}, s, 100.0 + 481)
        assert jobs.is_stale({"state": "running"}, s, 1e9)  # no start time: a dead legacy row


# --- 4. the budget counts download, index and model calls -----------------------


class TestBudget:
    def _settings(self) -> Settings:
        # per finding from the model call on: 2 * 50 (the model call and its one
        # repair re-ask, no retries) + 2 * 30 (runs) + 15 = 175 s
        return _settings(proof_job_budget_seconds=300.0, llm_timeout=50.0)

    def test_slow_download_and_index_stop_before_the_model_call(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        runs = _scripted_sandbox(monkeypatch)
        clock = _Clock()
        real_fetch = jobs.run_proof_stage.__globals__["fetch_snapshot"]

        def slow_fetch(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            clock.now += 80.0  # the download
            return real_fetch(*a, **kw)

        from ido.proof import stage as stage_mod

        real_index = stage_mod.HeadIndex.index

        def slow_index(self):  # noqa: ANN001, ANN202
            clock.now += 60.0  # the index build
            return real_index(self)

        monkeypatch.setattr("ido.proof.stage.fetch_snapshot", slow_fetch)
        monkeypatch.setattr(stage_mod.HeadIndex, "index", slow_index)
        gh = _github()
        llm = _proof_llm()
        review = _posted_review(db_session, gh, [_gated(0), _gated(1)])
        before = _bodies(gh)
        meta = jobs.run_proof_job_with(
            db_session,
            review_id=review.id,
            github=gh,
            client=llm,
            settings=self._settings(),
            clock=clock,
        )
        # 300 - 140 = 160 s left < 175 s: no model call is started
        assert llm.calls == [] and runs == []
        assert meta["state"] == "done" and meta["attempted"] == 0
        assert meta["budget_stopped"] == 2
        assert _bodies(gh) == before
        assert {r.proof_status for r in db_session.scalars(select(Finding))} == {None}

    def test_each_model_call_is_counted_at_its_timeout(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        clock = _Clock()
        llm = _proof_llm()
        real_structured = llm.structured

        def slow_structured(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            clock.now += 20.0  # a real call: well under its 100 s timeout
            return real_structured(*a, **kw)

        monkeypatch.setattr(llm, "structured", slow_structured)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0), _gated(1)])
        meta = jobs.run_proof_job_with(
            db_session,
            review_id=review.id,
            github=gh,
            client=llm,
            settings=self._settings(),
            clock=clock,
        )
        # first finding: 300 >= 175, proven; then 280 left >= 175, second proven
        assert meta["proven"] == 2 and "budget_stopped" not in meta

    def test_a_long_model_timeout_fits_fewer_findings(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        clock = _Clock()
        llm = _proof_llm()
        real_structured = llm.structured

        def slow_structured(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            clock.now += 20.0
            return real_structured(*a, **kw)

        monkeypatch.setattr(llm, "structured", slow_structured)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0), _gated(1)])
        # queued with the same budget (the job never plans past its queued budget)
        review.models = {**review.models, "proof": {**review.models["proof"], "budget_s": 320.0}}
        db_session.commit()
        meta = jobs.run_proof_job_with(
            db_session,
            review_id=review.id,
            github=gh,
            client=llm,
            # 320 s budget - 20 s kept for the head re-check = 300 s for proofs
            settings=_settings(proof_job_budget_seconds=320.0, llm_timeout=105.0),
            clock=clock,
        )
        # need 2 * 105 + 75 = 285 s per finding: 300 fits the first, 280 left does not
        assert meta["proven"] == 1 and meta["budget_stopped"] == 1
        assert meta["budget_stopped_keys"] == ["F-TEST1"]
        assert len(llm.calls) == 1
        assert "1 of 2 proven. 1 not run" in _summary(gh, review)
        rows = {r.external_key: r for r in db_session.scalars(select(Finding))}
        assert rows["F-TEST0"].proof_status == "proven" and rows["F-TEST1"].proof_status is None

    def test_model_call_overrunning_its_timeout_stops_before_the_runs(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        runs = _scripted_sandbox(monkeypatch)
        clock = _Clock()
        llm = _proof_llm()
        real_structured = llm.structured

        def retried(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            clock.now += 250.0  # a provider far past its 2 x 50 s worst case
            return real_structured(*a, **kw)

        monkeypatch.setattr(llm, "structured", retried)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        before = _bodies(gh)
        meta = jobs.run_proof_job_with(
            db_session,
            review_id=review.id,
            github=gh,
            client=llm,
            settings=self._settings(),
            clock=clock,
        )
        assert runs == [] and meta["budget_stopped"] == 1 and meta["proven"] == 0
        assert _bodies(gh) == before
        assert db_session.scalar(select(Finding)).proof_status is None  # type: ignore[union-attr]

    def test_no_time_for_the_control_run_leaves_the_finding_untouched(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        clock = _Clock()
        runs = _scripted_sandbox(monkeypatch)
        from ido.proof import stage as stage_mod

        scripted = stage_mod.run_test

        def slow_head_run(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            clock.now += 260.0  # the head run overran (sandbox start-up, cleanup)
            return scripted(*a, **kw)

        monkeypatch.setattr("ido.proof.stage.run_test", slow_head_run)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        before = _bodies(gh)
        meta = jobs.run_proof_job_with(
            db_session,
            review_id=review.id,
            github=gh,
            client=_proof_llm(),
            settings=self._settings(),
            clock=clock,
        )
        assert runs == ["repo"]  # no control run on the base
        assert meta["proven"] == 0 and meta["budget_stopped"] == 1
        assert _bodies(gh) == before
        assert db_session.scalar(select(Finding)).proof_status is None  # type: ignore[union-attr]


# --- 5. stale head -------------------------------------------------------------


class TestStaleHead:
    def test_newer_commits_label_the_proof_with_its_commit(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        gh._pull = {"number": 3, "head": {"sha": NEWER}}  # a push while the proof ran
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert meta["proven"] == 1 and meta["stale_head"] == NEWER
        (body,) = _bodies(gh)
        first = body.splitlines()[0]
        assert "✅ PROVEN on commit `c0ffee0`** — " in first
        assert "· ✅ PROVEN** — " not in first  # never PROVEN as if current
        assert "Proven on commit `c0ffee0`. The PR has newer commits (now `deadbee`)" in body
        assert "Proven on commit `c0ffee0`; the PR has newer commits" in _summary(gh, review)
        edits = [e for e in db_session.scalars(select(AuditEvent)) if e.action.endswith("updated")]
        assert any(e.payload.get("stale_head") == NEWER for e in edits)

    def test_current_head_is_plain_proven(self, db_session, monkeypatch, proof_queue) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        (body,) = _bodies(gh)
        assert "· ✅ PROVEN** — " in body.splitlines()[0] and "newer commits" not in body
        # checked before the edit, and once more after the last edit
        assert [c["op"] for c in gh.calls].count("get_pull") == 2

    def test_unreadable_head_is_labelled_not_current(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])

        def down(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            raise GitHubError(502, "bad gateway")

        monkeypatch.setattr(gh, "get_pull", down)
        jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        (body,) = _bodies(gh)
        assert "✅ PROVEN on commit `c0ffee0`** — " in body.splitlines()[0]
        assert "could not check whether the PR has newer commits" in body
        assert "could not check the PR head" in _summary(gh, review)

    def test_label_is_replaced_not_stacked(self) -> None:
        body = "**⚠️ high · correctness** — alpha is wrong\nrest"
        stale = {"status": "proven", "head_sha": HEAD, "stale_head": NEWER, "language": "x"}
        once = with_proof_result(body, stale)
        twice = with_proof_result(once, stale)
        assert twice == once and twice.count("PROVEN on commit") == 1
        current = with_proof_result(once, {**stale, "stale_head": ""})
        assert "on commit `c0ffee0`**" not in current and "· ✅ PROVEN** — " in current
        assert current.count(PROOF_MARKER) == 1


# --- 6. the summary's final count ----------------------------------------------


class TestSummaryFinalCount:
    def test_running_line_becomes_the_final_count(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0), _gated(1)])
        assert "are running in a sandbox" in _summary(gh, review)
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        summary = _summary(gh, review)
        assert "Proof tests finished: 2 of 2 proven." in summary
        assert "are running" not in summary
        assert meta["summary_updated"] is True and review.summary == summary
        assert "proof_summary_updated" in _actions(db_session)

    def test_none_proven(self, db_session, monkeypatch, proof_queue) -> None:
        _scripted_sandbox(monkeypatch, head="passed")
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert "Proof tests finished: 0 of 1 proven.*" in _summary(gh, review)

    def test_summary_edit_failure_is_audited_and_harmless(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        gh._update_review_errors = [GitHubError(500, "boom")]
        review = _posted_review(db_session, gh, [_gated(0)])
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert meta["state"] == "done" and meta["proven"] == 1 and meta["comments_edited"] == 1
        assert meta["summary_updated"] is False
        assert "are running" in _summary(gh, review)
        assert "proof_summary_update_failed" in _actions(db_session)

    def test_crash_sets_the_did_not_finish_line(self, db_session, monkeypatch, proof_queue) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])

        def crash(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            raise RuntimeError("unexpected")

        monkeypatch.setattr("ido.proof.jobs.run_proof_job_with", crash)
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)
        monkeypatch.setattr(
            "ido.llm.router.build_router",
            lambda **kw: __import__("ido.llm.router", fromlist=["ModelRouter"]).ModelRouter.single(
                _proof_llm()
            ),
        )
        jobs.run_proof_job(str(review.id))
        assert "Proof tests did not finish" in _summary(gh, review)

    def test_the_posted_pending_line_is_found(self) -> None:
        g = _gated(0)
        summary = format_summary(
            postable=[g],
            rejected_count=0,
            truncated=False,
            skipped=[],
            injection_flag=False,
            model_summary="",
            prompt_version="v1",
            model_id="m",
            proofs_pending=3,
        )
        final = with_proofs_final(summary, proofs_final_line(proven=2, total=3))
        assert "Proof tests finished: 2 of 3 proven.*" in final and "are running" not in final
        assert with_proofs_final("## Ido review\nnothing pending", "x") == ""

    @pytest.mark.parametrize(
        ("kw", "expected"),
        [
            ({"proven": 2, "total": 3}, "*Proof tests finished: 2 of 3 proven.*"),
            ({"proven": 0, "total": 2, "not_run": 2}, "2 not run (the proof time budget"),
        ],
    )
    def test_final_line(self, kw: dict, expected: str) -> None:
        assert expected in proofs_final_line(**kw)


def test_metrics_report_the_proof_queue_when_proof_is_on(monkeypatch) -> None:
    from ido.api import metrics
    from ido.core.config import get_settings

    monkeypatch.setenv("IDO_REDIS_URL", "redis://127.0.0.1:1/0")  # unreachable: depth -1
    get_settings.cache_clear()
    assert not any('queue="proof"' in line for line in metrics._queue_lines())
    monkeypatch.setenv("IDO_PROOF_ENABLED", "true")
    get_settings.cache_clear()
    assert 'ido_queue_depth{queue="proof"} -1' in metrics._queue_lines()
    get_settings.cache_clear()

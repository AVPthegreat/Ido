"""No proof is ever stuck "running" (fix 8, 6 Dec 2026).

1. A sweep (every Ido worker: on start, then every IDO_PROOF_SWEEP_SECONDS)
   marks a killed worker's stale "running" row failed and the summary says
   "did not finish", without a second run of the job.
2. The proof client never retries and has no fallback; the budget reserves
   its true worst case (first call + one repair re-ask): a slow model never
   pushes the job past its budget.
3. Proof on with no worker on the proof queue: check-config and /metrics
   say so (the public /readyz does not), and a "queued" row older than budget + grace is swept.
4. Paused / switched off: the summary says the proofs were cancelled
   (tested in test_proof_fix7.TestPaused).
5. After the last edit the PR head is read once more; if it moved, the
   edited comments are relabelled "PROVEN on commit <sha>".
"""

from __future__ import annotations

import sys
import types

import pytest
from sqlalchemy import select

from ido.db.models import AuditEvent, Finding, Review
from ido.github.client import GitHubError
from ido.github.fake import FakeGitHubClient
from ido.llm import router as router_mod
from ido.proof import jobs
from ido.proof.stage import ProofConfig
from tests.integration.test_proof_deferred import (
    HEAD,
    TEST,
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


def _summary(gh: FakeGitHubClient, review: Review) -> str:
    return gh.review_bodies[int(review.comment_id)]


def _set_proof(session, review: Review, **kw: object) -> None:
    review.models = {**review.models, "proof": {**review.models["proof"], **kw}}
    session.commit()


def _no_worker(idle_s: float = 1e9) -> jobs.QueueProbe:
    """No proof worker alive for `idle_s` (fix 9: the only way, with a lost RQ
    job, that a queued row is closed)."""
    return lambda _now: jobs.QueueView(idle_s=idle_s, job_waiting=lambda _id: True)


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


# --- 1. the sweep -----------------------------------------------------------------


class TestSweep:
    def test_killed_worker_row_is_failed_and_summary_says_did_not_finish(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        """The worker was SIGKILLed mid-job: no second run of it ever comes."""
        runs = _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0), _gated(1)])
        s = _settings()
        _set_proof(db_session, review, state="running", started_at=1000.0)
        comments = _bodies(gh)
        now = 1000.0 + jobs.stale_after(s) + 1
        closed = jobs.sweep_stale_proofs(
            db_session, settings=s, github_for=lambda _s, _r: gh, wall=lambda: now
        )
        assert closed == [review.id]
        db_session.refresh(review)
        proof = review.models["proof"]
        assert proof["state"] == "failed" and "worker stopped" in proof["error"]
        summary = _summary(gh, review)
        assert "did not finish" in summary and "are running" not in summary
        assert _bodies(gh) == comments and runs == []  # findings stay as posted
        assert {r.proof_status for r in db_session.scalars(select(Finding))} == {None}
        assert "proof_job_failed" in _actions(db_session)
        # a second sweep (or another worker's) finds nothing to do
        n_calls = len(gh.calls)
        again = jobs.sweep_stale_proofs(
            db_session, settings=s, github_for=lambda _s, _r: gh, wall=lambda: now + 999
        )
        assert again == [] and len(gh.calls) == n_calls

    def test_live_rows_and_final_rows_are_left_alone(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        s = _settings()
        for state in ("running", "done", "cancelled", "failed"):
            _set_proof(db_session, review, state=state, started_at=1000.0)
            closed = jobs.sweep_stale_proofs(
                db_session,
                settings=s,
                github_for=lambda _s, _r: gh,
                wall=lambda: 1000.0 + jobs.stale_after(s) - 1,
            )
            assert closed == []
            db_session.refresh(review)
            assert review.models["proof"]["state"] == state
        assert "are running" in _summary(gh, review)

    def test_a_late_job_after_the_sweep_does_nothing(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        runs = _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        s = _settings()
        _set_proof(db_session, review, queued_at=1000.0)
        jobs.sweep_stale_proofs(
            db_session,
            settings=s,
            github_for=lambda _s, _r: gh,
            wall=lambda: 1000.0 + jobs.stale_after(s) + 1,
            probe=_no_worker(),
        )
        llm = _proof_llm()
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=llm, settings=s
        )
        assert meta["state"] == "failed" and llm.calls == [] and runs == []

    def test_github_problem_still_closes_the_row_and_the_sweep_goes_on(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        gh = _github()
        first = _posted_review(db_session, gh, [_gated(0)])
        _set_proof(db_session, first, state="running", started_at=1.0)
        second = Review(
            review_job_id=first.review_job_id,
            pull_request_id=first.pull_request_id,
            commit_sha=HEAD,
            comment_id=first.comment_id,
            summary=first.summary,
            models={"proof": {**first.models["proof"], "state": "running", "started_at": 1.0}},
        )
        db_session.add(second)
        db_session.commit()

        def github_for(_session, review: Review) -> object:
            if review.id == first.id:
                raise LookupError("no installation token")
            return gh

        def broken_update(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            raise RuntimeError("installation token: app not configured")

        monkeypatch.setattr(gh, "update_review", broken_update)
        closed = jobs.sweep_stale_proofs(
            db_session, settings=_settings(), github_for=github_for, wall=lambda: 1e9
        )
        assert closed == [first.id, second.id]
        for r in (first, second):
            db_session.refresh(r)
            assert r.models["proof"]["state"] == "failed"
        assert _actions(db_session).count("proof_summary_update_failed") == 2

    def test_sweep_now_uses_the_configured_database(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        """The worker's entry: its own engine, the real GitHub client builder."""
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        _set_proof(db_session, review, state="running", started_at=1.0)
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda session, repo: gh)
        from ido.core.config import get_settings

        assert jobs.sweep_now(get_settings()) == 1
        db_session.expire_all()
        fresh = db_session.get(Review, review.id)
        assert fresh is not None and fresh.models["proof"]["state"] == "failed"
        assert jobs.sweep_now(get_settings()) == 0
        assert "did not finish" in _summary(gh, review)

    def test_sweep_now_never_raises(self, monkeypatch) -> None:
        def boom(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            raise RuntimeError("database down")

        monkeypatch.setattr(jobs, "sweep_stale_proofs", boom)
        assert jobs.sweep_now(_settings()) == 0


class TestWorkerSweeps:
    def _worker(self, monkeypatch) -> tuple[object, list[str]]:
        from rq import Worker

        from ido.queue import worker as worker_mod

        calls: list[str] = []
        monkeypatch.setattr(Worker, "run_maintenance_tasks", lambda self: calls.append("rq"))
        monkeypatch.setattr(
            jobs, "sweep_now", lambda s=None, edits=True: calls.append(f"sweep:{edits}") or 0
        )
        w = worker_mod.IdoWorker.__new__(worker_mod.IdoWorker)  # no Redis needed
        return w, calls

    def test_maintenance_sweeps_when_proof_is_on(self, monkeypatch) -> None:
        w, calls = self._worker(monkeypatch)
        monkeypatch.setenv("IDO_PROOF_ENABLED", "true")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        w.run_maintenance_tasks()  # type: ignore[attr-defined]
        assert calls == ["rq", "sweep:False"]  # not a proof worker: DB state only
        get_settings.cache_clear()

    def test_no_sweep_when_proof_is_off(self, monkeypatch) -> None:
        w, calls = self._worker(monkeypatch)
        w.run_maintenance_tasks()  # type: ignore[attr-defined]
        assert calls == ["rq"]

    def test_a_failing_sweep_never_stops_the_worker(self, monkeypatch) -> None:
        w, _ = self._worker(monkeypatch)
        monkeypatch.setenv("IDO_PROOF_ENABLED", "true")
        from ido.core.config import get_settings

        get_settings.cache_clear()

        def boom(s=None, edits=True):  # noqa: ANN001, ANN202
            raise RuntimeError("boom")

        monkeypatch.setattr(jobs, "sweep_now", boom)
        w.run_maintenance_tasks()  # type: ignore[attr-defined]
        get_settings.cache_clear()

    def test_main_sets_the_sweep_interval(self, monkeypatch) -> None:
        from ido.queue import worker as worker_mod

        seen: dict = {}

        class FakeWorker:
            def __init__(self, queues, **kw):  # noqa: ANN001, ANN003
                seen.update(queues=queues, **kw)

            def work(self, **kw):  # noqa: ANN003, ANN202
                seen["work"] = kw

        monkeypatch.setattr(worker_mod, "IdoWorker", FakeWorker)
        monkeypatch.setattr(worker_mod, "setup_logging", lambda: None)
        monkeypatch.setenv("IDO_PROOF_SWEEP_SECONDS", "5")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        worker_mod.main()
        assert seen["maintenance_interval"] == worker_mod.MIN_SWEEP_SECONDS
        assert seen["work"] == {"with_scheduler": True}
        get_settings.cache_clear()
        assert worker_mod.sweep_interval(_settings(proof_sweep_seconds=300)) == 300


# --- 2. a slow model never pushes the job past its budget ---------------------------


class TestModelWorstCase:
    def test_proof_role_never_retries_and_has_no_fallback(self) -> None:
        s = _settings(
            llm_api_key="k", llm_max_retries=5, llm_fallback_model="other/model", llm_timeout=40
        )
        router = router_mod.build_router(settings=s)
        proof = router.for_role("proof")
        assert proof.max_retries == 0 and proof.fallback_model == ""  # type: ignore[attr-defined]
        reviewer = router.for_role("reviewer")
        assert reviewer is not proof
        assert ProofConfig.from_settings(s).model_timeout_s == 2 * 40.0
        assert router_mod.PROOF_MODEL_CALLS == 2

    @pytest.mark.parametrize("behaviour", ["timeout", "garbage", "garbage_then_ok"])
    def test_slow_model_with_retries_configured_stays_in_budget(
        self, db_session, monkeypatch, proof_queue, behaviour: str
    ) -> None:
        """Every provider call takes its full timeout; IDO_LLM_MAX_RETRIES and a
        fallback are configured. The job (3 findings) still ends inside its
        budget, so far inside budget + grace."""
        import litellm

        clock = _Clock()
        runs = _scripted_sandbox(monkeypatch)
        from ido.proof import stage as stage_mod

        scripted = stage_mod.run_test

        def timed_run(pc, **kw):  # noqa: ANN001, ANN003, ANN202
            clock.now += pc.timeout_s  # every sandbox run at its full timeout
            return scripted(pc, **kw)

        monkeypatch.setattr("ido.proof.stage.run_test", timed_run)
        timeout_s = 40.0
        s = _settings(
            llm_api_key="k",
            llm_timeout=timeout_s,
            llm_max_retries=3,
            llm_fallback_model="other/fallback",
            llm_retry_base_seconds=10.0,
            proof_job_budget_seconds=300.0,
        )
        monkeypatch.setenv("IDO_LLM_RETRY_BASE_SECONDS", "10")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        calls: list[str] = []

        def completion(**kw):  # noqa: ANN003, ANN202
            calls.append(kw["model"])
            clock.now += kw["timeout"]  # the call runs to its timeout
            if behaviour == "timeout":
                raise litellm.Timeout("slow", model=kw["model"], llm_provider="anthropic")
            ok = behaviour == "garbage_then_ok" and len(calls) % 2 == 0
            content = (
                '{"can_prove": true, "language": "python", "test_code": '
                + __import__("json").dumps(TEST)
                + ', "expected_exception": "AssertionError", "explanation": "x"}'
                if ok
                else "not json at all"
            )
            msg = types.SimpleNamespace(content=content)
            return types.SimpleNamespace(choices=[types.SimpleNamespace(message=msg)], usage=None)

        client = router_mod.proof_client(
            "anthropic/proof-model",
            cache=False,
            completion=completion,
            sleep=lambda d: setattr(clock, "now", clock.now + d),
        )
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0), _gated(1), _gated(2)])
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=client, settings=s, clock=clock
        )
        get_settings.cache_clear()
        assert meta["state"] == "done"
        assert clock.now <= jobs.job_budget(s)  # never past the budget
        assert clock.now <= jobs.job_budget(s) + jobs.STALE_GRACE_S
        assert "other/fallback" not in calls  # no fallback model
        per_finding = {"timeout": 1, "garbage": 2, "garbage_then_ok": 2}[behaviour]
        assert len(calls) == per_finding * meta["attempted"]  # no transport retry
        if behaviour == "garbage_then_ok":
            # 2 x 40 + 2 x 30 + 15 = 155 s per finding: one fits in 300, not two
            assert meta["proven"] == 1 and meta["budget_stopped"] == 2 and len(runs) == 2


# --- 3. no worker on the proof queue ------------------------------------------------


class TestNoProofWorker:
    def test_stale_queued_row_is_swept(self, db_session, monkeypatch, proof_queue) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        s = _settings()
        queued_at = float(review.models["proof"]["queued_at"])
        assert queued_at > 0
        # no proof worker, but not for longer than the grace yet
        early = jobs.sweep_stale_proofs(
            db_session,
            settings=s,
            github_for=lambda _s, _r: gh,
            wall=lambda: queued_at + jobs.stale_after(s) + 1,
            probe=_no_worker(jobs.STALE_GRACE_S - 1),
        )
        assert early == []
        closed = jobs.sweep_stale_proofs(
            db_session,
            settings=s,
            github_for=lambda _s, _r: gh,
            wall=lambda: queued_at + jobs.STALE_GRACE_S + 1,
            probe=_no_worker(jobs.STALE_GRACE_S + 1),
        )
        assert closed == [review.id]
        db_session.refresh(review)
        assert review.models["proof"]["state"] == "failed"
        assert "no proof worker" in review.models["proof"]["error"]
        assert "did not finish" in _summary(gh, review)

    def test_legacy_queued_row_is_dated_by_the_review(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        proof = {k: v for k, v in review.models["proof"].items() if k != "queued_at"}
        review.models = {**review.models, "proof": proof}
        db_session.commit()
        created = jobs._created_ts(review)
        assert created is not None
        s = _settings()
        assert (
            jobs.sweep_stale_proofs(
                db_session,
                settings=s,
                github_for=lambda _s, _r: gh,
                wall=lambda: created + 5,
                probe=_no_worker(),
            )
            == []
        )
        assert jobs.sweep_stale_proofs(
            db_session,
            settings=s,
            github_for=lambda _s, _r: gh,
            wall=lambda: created + jobs.STALE_GRACE_S + 5,
            probe=_no_worker(),
        ) == [review.id]

    def test_enqueue_failed_row_is_swept_at_once(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        _set_proof(db_session, review, state="enqueue_failed", error="redis down")
        closed = jobs.sweep_stale_proofs(
            db_session, settings=_settings(), github_for=lambda _s, _r: gh
        )
        assert closed == [review.id]
        assert "did not finish" in _summary(gh, review)

    def test_is_stale_states(self) -> None:
        s = _settings(proof_job_budget_seconds=300.0)
        idle = jobs.QueueView(idle_s=1e9, job_waiting=lambda _id: True)
        q = {"state": "queued", "queued_at": 100.0}
        assert not jobs.is_stale({"state": "queued"}, s, 1e9, queue=idle)  # undated: unknown
        assert not jobs.is_stale(q, s, 1e9)  # no queue view: may be waiting its turn
        assert not jobs.is_stale(q, s, 280.0, queue=idle)  # inside the grace
        assert jobs.is_stale(q, s, 281.0, queue=idle)
        assert jobs.is_stale({"state": "queued"}, s, 281.0, fallback_since=100.0, queue=idle)
        assert jobs.is_stale({"state": "enqueue_failed"}, s, 0.0)
        assert not jobs.is_stale({"state": "done", "started_at": 0.0}, s, 1e9)

    def _fake_rq(self, monkeypatch, workers: int | Exception) -> None:
        class FakeQueue:
            def __init__(self, name: str, connection: object) -> None:
                self.name = name

        class FakeWorker:
            @staticmethod
            def all(connection: object, queue: FakeQueue) -> list:
                if isinstance(workers, Exception):
                    raise workers
                assert queue.name == "proof"
                return [object()] * workers

        monkeypatch.setitem(
            sys.modules, "rq", types.SimpleNamespace(Queue=FakeQueue, Worker=FakeWorker)
        )

    def test_warning_when_no_worker(self, monkeypatch) -> None:
        self._fake_rq(monkeypatch, 0)
        warning = jobs.proof_worker_warning(_settings(), connection=object())
        assert "no worker listens on the 'proof' queue" in warning
        assert "IDO_WORKER_QUEUES=proof" in warning

    def test_no_warning_with_a_worker_or_proof_off(self, monkeypatch) -> None:
        self._fake_rq(monkeypatch, 1)
        assert jobs.proof_worker_warning(_settings(), connection=object()) == ""
        assert jobs.proof_worker_warning(_settings(proof_enabled=False)) == ""

    def test_redis_down_is_a_warning_not_a_crash(self, monkeypatch) -> None:
        self._fake_rq(monkeypatch, ConnectionError("refused"))
        warning = jobs.proof_worker_warning(_settings(), connection=object())
        assert "could not check" in warning

    def test_check_config_warns(self, monkeypatch, capsys) -> None:
        self._fake_rq(monkeypatch, 0)
        monkeypatch.setattr(
            "redis.Redis.from_url", classmethod(lambda cls, *a, **kw: object()), raising=False
        )
        monkeypatch.setenv("IDO_PROOF_ENABLED", "true")
        monkeypatch.setattr(sys, "argv", ["ido", "check-config"])
        from ido.cli import main
        from ido.core.config import get_settings

        get_settings.cache_clear()
        main()
        out = capsys.readouterr().out
        assert "proof.enabled         = True" in out
        assert "WARNING: IDO_PROOF_ENABLED is true but no worker listens" in out
        get_settings.cache_clear()

    def test_public_readyz_does_not_warn(self, monkeypatch) -> None:
        """The warning is check-config's: the public /readyz names no setup."""
        from fastapi.testclient import TestClient

        from ido.api.app import create_app
        from ido.api.deps import ComponentHealth, db_readiness, redis_readiness

        monkeypatch.setattr(jobs, "proof_worker_warning", lambda s: "no proof worker")
        app = create_app()
        app.dependency_overrides[db_readiness] = lambda: ComponentHealth("postgres", True)
        app.dependency_overrides[redis_readiness] = lambda: ComponentHealth("redis", True)
        body = TestClient(app).get("/readyz").json()
        assert body == {"status": "ok", "checks": {"postgres": "ok", "redis": "ok"}}

    def test_metrics_report_proof_workers(self, monkeypatch) -> None:
        from ido.api import metrics

        monkeypatch.setattr(jobs, "proof_workers", lambda s, conn: 0)
        lines = metrics._proof_worker_lines(_settings())
        assert 'ido_proof_queue_workers{queue="proof"} 0' in lines


# --- 5. the head moved after the last edit -----------------------------------------


class TestRecheckAfterLastEdit:
    def test_moved_head_relabels_the_edited_comments(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        current, moved = {"number": 3, "head": {"sha": HEAD}}, {"number": 3, "head": {"sha": NEWER}}
        gh._pull_by_call = [current, current, moved]  # a push after the last edit
        review = _posted_review(db_session, gh, [_gated(0), _gated(1)])
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert meta["proven"] == 2 and meta["stale_head"] == NEWER
        for body in _bodies(gh):
            first = body.splitlines()[0]
            assert "✅ PROVEN on commit `c0ffee0` · " in first
            assert "· ✅ PROVEN · " not in first
            assert "The PR has newer commits (now `deadbee`)" in body
        assert "on commit `c0ffee0`; the PR has newer commits" in _summary(gh, review)
        assert _actions(db_session).count("proof_comment_relabelled") == 2
        assert [c["op"] for c in gh.calls].count("get_pull") == 3

    def test_unchanged_head_is_one_extra_read_and_no_edit(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        ops = [c["op"] for c in gh.calls]
        assert ops.count("get_pull") == 2 and ops.count("update_review_comment") == 1
        assert "proof_comment_relabelled" not in _actions(db_session)

    def test_unreadable_head_on_recheck_changes_nothing(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        real = gh.get_pull
        seen: list[int] = []

        def flaky(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            seen.append(1)
            if len(seen) > 1:
                raise GitHubError(502, "bad gateway")
            return real(*a, **kw)

        monkeypatch.setattr(gh, "get_pull", flaky)
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        (body,) = _bodies(gh)
        assert "· ✅ PROVEN · " in body.splitlines()[0]  # verified current at its edit
        assert "stale_head" not in meta

    def test_relabel_failure_is_audited(self, db_session, monkeypatch, proof_queue) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        current, moved = {"number": 3, "head": {"sha": HEAD}}, {"number": 3, "head": {"sha": NEWER}}
        gh._pull_by_call = [current, moved]
        review = _posted_review(db_session, gh, [_gated(0)])
        real = gh.update_review_comment
        n: list[int] = []

        def second_fails(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            n.append(1)
            if len(n) > 1:
                raise GitHubError(502, "bad gateway")
            return real(*a, **kw)

        monkeypatch.setattr(gh, "update_review_comment", second_fails)
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert meta["state"] == "done"
        assert "proof_comment_relabel_failed" in _actions(db_session)

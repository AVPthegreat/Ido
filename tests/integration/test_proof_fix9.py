"""The sweep never fails a healthy proof (fix 9, 6 Dec 2026).

1. A queued row that is only waiting its turn is never swept: only when no
   proof worker has been alive for longer than the grace, or its RQ job left
   the proof queue.
2. Stale = max(the job's own budget, this server's budget) + grace on the
   database clock; every later state write of the job is a compare-and-set
   on 'running', and a job that lost it makes no more GitHub edits.
3. IDO_PAUSED: the sweep does nothing.
4. A partial expression index serves the sweep query (alembic proof_0002).
5. Bounded sweeps; GitHub edits only on proof workers.
6. Suspended / removed installations and tenants: DB fixed, no GitHub call.
7. The head re-check respects the RQ timeout.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import select, text

from ido.db.models import Installation, Repository, Review
from ido.db.models_billing import Tenant
from ido.github.fake import FakeGitHubClient
from ido.proof import jobs
from tests.conftest import _PG_URL
from tests.integration.test_proof_deferred import (
    _bodies,
    _gated,
    _github,
    _posted_review,
    _proof_llm,
    _scripted_sandbox,
    _settings,
)
from tests.integration.test_proof_fix8 import NEWER, _actions, _Clock, _set_proof, _summary

ROOT = Path(__file__).resolve().parents[2]


def _view(idle_s: float | None = None, waiting: bool = True) -> jobs.QueueProbe:
    return lambda _now: jobs.QueueView(idle_s=idle_s, job_waiting=lambda _id: waiting)


def _sweep(session, gh: FakeGitHubClient, **kw: object) -> list[int]:
    kw.setdefault("settings", _settings())
    return jobs.sweep_stale_proofs(session, github_for=lambda _s, _r: gh, **kw)  # type: ignore[arg-type]


def _state(session, review: Review) -> str:
    session.refresh(review)
    return str(review.models["proof"]["state"])


def _extra_reviews(session, first: Review, n: int, **proof: object) -> list[Review]:
    rows = []
    for _ in range(n):
        r = Review(
            review_job_id=first.review_job_id,
            pull_request_id=first.pull_request_id,
            commit_sha=first.commit_sha,
            comment_id=first.comment_id,
            summary=first.summary,
            models={"proof": {**first.models["proof"], **proof}},
        )
        session.add(r)
        rows.append(r)
    session.commit()
    return rows


# --- 1. a queued row waiting its turn ------------------------------------------------


class TestQueuedWaitingItsTurn:
    def test_one_worker_three_reviews_job_three_is_never_swept(
        self, db_session, proof_queue
    ) -> None:
        """One proof worker, busy; job 3 has waited 600 s: it is NOT failed."""
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        queued_at = float(review.models["proof"]["queued_at"])
        closed = _sweep(
            db_session,
            gh,
            wall=lambda: queued_at + 600.0,
            probe=_view(idle_s=None, waiting=True),
        )
        assert closed == [] and _state(db_session, review) == "queued"
        assert "are running" in _summary(gh, review)

    def test_rq_job_gone_from_the_queue_is_swept(self, db_session, proof_queue) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        queued_at = float(review.models["proof"]["queued_at"])
        # just queued: the RQ job is pushed after the row is written
        gone = _view(idle_s=None, waiting=False)
        assert _sweep(db_session, gh, wall=lambda: queued_at + 5, probe=gone) == []
        closed = _sweep(db_session, gh, wall=lambda: queued_at + jobs.STALE_GRACE_S + 1, probe=gone)
        assert closed == [review.id] and _state(db_session, review) == "failed"
        assert "did not finish" in _summary(gh, review)

    def test_no_worker_counts_only_after_the_grace(self, db_session, proof_queue) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        later = float(review.models["proof"]["queued_at"]) + 10_000
        short = _view(idle_s=jobs.STALE_GRACE_S - 1)
        assert _sweep(db_session, gh, wall=lambda: later, probe=short) == []
        long = _view(idle_s=jobs.STALE_GRACE_S + 1)
        assert _sweep(db_session, gh, wall=lambda: later, probe=long) == [review.id]

    def test_unreadable_queue_keeps_queued_rows(self, db_session, proof_queue) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])

        def broken(_now: float) -> jobs.QueueView:
            raise ConnectionError("redis down")

        assert _sweep(db_session, gh, wall=lambda: 1e12, probe=broken) == []
        assert _sweep(db_session, gh, wall=lambda: 1e12) == []  # no probe at all
        assert _state(db_session, review) == "queued"

    def test_the_job_itself_runs_a_long_queued_row(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        """The proof worker picks job 3 up after 600 s: it runs, not fails."""
        _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        queued_at = float(review.models["proof"]["queued_at"])
        meta = jobs.run_proof_job_with(
            db_session,
            review_id=review.id,
            github=gh,
            client=_proof_llm(),
            settings=_settings(),
            wall=lambda: queued_at + 10_000,
        )
        assert meta["state"] == "done" and meta["proven"] == 1


class _FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}

    def delete(self, key: str) -> None:
        self.data.pop(key, None)

    def set(self, key: str, value: str, nx: bool = False, ex: int | None = None) -> None:
        if not (nx and key in self.data):
            self.data[key] = value.encode()

    def get(self, key: str) -> bytes | None:
        return self.data.get(key)


class TestRedisProbe:
    def test_no_worker_since_is_shared_and_cleared(self, monkeypatch) -> None:
        conn = _FakeRedis()
        workers = {"n": 0}
        monkeypatch.setattr(jobs, "proof_workers", lambda s, c: workers["n"])
        probe = jobs.RedisQueueProbe(_settings(), conn)
        assert probe(1000.0).idle_s == 0.0
        assert probe(1250.0).idle_s == 250.0  # since the first sweep that saw none
        assert jobs.RedisQueueProbe(_settings(), conn)(1300.0).idle_s == 300.0  # shared
        workers["n"] = 1
        assert probe(1400.0).idle_s is None and jobs.NO_WORKER_KEY not in conn.data
        workers["n"] = 0
        assert probe(2000.0).idle_s == 0.0  # the clock restarts

    def test_job_waiting_reads_the_rq_job(self, monkeypatch) -> None:
        from rq.exceptions import NoSuchJobError
        from rq.job import Job, JobStatus

        class FakeJob:
            def __init__(self, origin: str, status: JobStatus) -> None:
                self.origin, self.status = origin, status

            def get_status(self, refresh: bool = True) -> JobStatus:
                return self.status

        table: dict[str, object] = {
            "proof-1": FakeJob("proof", JobStatus.QUEUED),
            "proof-2": FakeJob("proof", JobStatus.STARTED),
            "proof-3": FakeJob("proof", JobStatus.FAILED),
            "proof-4": FakeJob("review", JobStatus.QUEUED),
        }

        def fetch(job_id: str, connection: object = None) -> object:
            if job_id not in table:
                raise NoSuchJobError(job_id)
            return table[job_id]

        monkeypatch.setattr(Job, "fetch", staticmethod(fetch))
        probe = jobs.RedisQueueProbe(_settings(), _FakeRedis())
        assert [probe.job_waiting(i) for i in (1, 2, 3, 4, 5)] == [
            True,
            True,
            False,
            False,
            False,
        ]


# --- 2. budget, database clock, compare-and-set ---------------------------------------


class TestBudgetAndClock:
    def test_stale_uses_the_larger_budget(self) -> None:
        s = _settings(proof_job_budget_seconds=300.0)
        meta = {"state": "running", "started_at": 0.0, "budget_s": 900.0}
        assert jobs.stale_after(s, meta) == 900.0 + jobs.STALE_GRACE_S
        assert not jobs.is_stale(meta, s, 700.0)  # old rule (300 + 180) would sweep it
        assert jobs.is_stale(meta, s, 900.0 + jobs.STALE_GRACE_S + 1)
        # a smaller queued budget never shortens this server's
        small = {**meta, "budget_s": 60.0}
        assert jobs.stale_after(s, small) == 300.0 + jobs.STALE_GRACE_S

    def test_deploy_with_a_larger_budget_never_sweeps_a_live_job(
        self, db_session, proof_queue
    ) -> None:
        """Queued with 900 s, the sweeper's server says 300 s: 700 s in, alive."""
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        _set_proof(db_session, review, state="running", started_at=1000.0, budget_s=900.0)
        s = _settings(proof_job_budget_seconds=300.0)
        assert _sweep(db_session, gh, settings=s, wall=lambda: 1700.0) == []
        assert _state(db_session, review) == "running"

    def test_sweep_uses_the_database_clock_not_the_host(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        now = jobs.db_now(db_session)
        _set_proof(db_session, review, state="running", started_at=now - 10)
        # the host clock is a day ahead: nothing changes
        monkeypatch.setattr("time.time", lambda: now + 86_400)
        assert _sweep(db_session, gh) == []
        s = _settings()
        _set_proof(db_session, review, started_at=now - jobs.stale_after(s) - 5)
        assert _sweep(db_session, gh, settings=s) == [review.id]

    def test_queued_and_claim_times_are_database_time(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        monkeypatch.setattr("time.time", lambda: 1.0)  # a broken host clock
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        db = jobs.db_now(db_session)
        assert abs(float(review.models["proof"]["queued_at"]) - db) < 60

    def test_swept_mid_run_makes_no_more_edits(self, db_session, monkeypatch, proof_queue) -> None:
        """A sweep closes the job while its first proof runs: no PROVEN edit,
        no final count; the summary keeps "did not finish"; spending stops."""
        runs = _scripted_sandbox(monkeypatch)
        from ido.proof import stage as stage_mod

        scripted = stage_mod.run_test
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0), _gated(1)])
        comments = _bodies(gh)
        swept: list[int] = []

        def run_then_get_swept(pc, **kw):  # noqa: ANN001, ANN003, ANN202
            if not swept:
                # another worker's sweep (its own view of the row)
                db_session.refresh(review)
                meta = {**review.models["proof"], "state": "swept"}
                assert jobs._transition(db_session, review, expect="running", meta=meta)
                assert jobs.report_swept(db_session, review, github_for=lambda _s, _r: gh)
                swept.append(1)
            return scripted(pc, **kw)

        monkeypatch.setattr("ido.proof.stage.run_test", run_then_get_swept)
        llm = _proof_llm()
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=llm, settings=_settings()
        )
        assert meta["state"] == "failed"
        assert _bodies(gh) == comments  # no PROVEN badge
        summary = _summary(gh, review)
        assert "did not finish" in summary and "Proof tests finished" not in summary
        assert len(llm.calls) == 1 and len(runs) == 2  # the second finding never ran
        assert "proof_job_lost_to_sweep" in _actions(db_session)

    def test_swept_after_the_last_edit_skips_the_final_count(
        self, db_session, monkeypatch, proof_queue
    ) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        real = jobs.CommentEditor.recheck_head

        def sweep_then_recheck(self, time_left=None):  # noqa: ANN001, ANN202
            meta = {**self.review.models["proof"], "state": "failed"}
            jobs._transition(self.session, self.review, expect="running", meta=meta)
            return real(self, time_left=time_left)

        monkeypatch.setattr(jobs.CommentEditor, "recheck_head", sweep_then_recheck)
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert meta["state"] == "failed"
        assert "Proof tests finished" not in _summary(gh, review)

    def test_mark_failed_is_a_compare_and_set(self, db_session, proof_queue) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        _set_proof(db_session, review, state="swept")
        assert not jobs._mark_failed(db_session, review.id, RuntimeError("x"))
        assert _state(db_session, review) == "swept"
        _set_proof(db_session, review, state="running")
        assert jobs._mark_failed(db_session, review.id, RuntimeError("x"))
        assert _state(db_session, review) == "failed"


# --- 3. paused ------------------------------------------------------------------------


class TestPaused:
    def test_sweep_does_nothing_when_paused(self, db_session, proof_queue) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        _set_proof(db_session, review, state="running", started_at=1.0)
        n = len(gh.calls)
        closed = _sweep(db_session, gh, settings=_settings(paused=True), wall=lambda: 1e12)
        assert closed == [] and _state(db_session, review) == "running" and len(gh.calls) == n
        assert jobs.sweep_now(_settings(paused=True)) == 0

    def test_worker_maintenance_skips_the_sweep(self, monkeypatch) -> None:
        from rq import Worker

        from ido.core.config import get_settings
        from ido.queue import worker as worker_mod

        calls: list[str] = []
        monkeypatch.setattr(Worker, "run_maintenance_tasks", lambda self: calls.append("rq"))
        monkeypatch.setattr(jobs, "sweep_now", lambda s=None, edits=True: calls.append("sweep"))
        monkeypatch.setenv("IDO_PROOF_ENABLED", "true")
        monkeypatch.setenv("IDO_PAUSED", "true")
        get_settings.cache_clear()
        w = worker_mod.IdoWorker.__new__(worker_mod.IdoWorker)
        w.run_maintenance_tasks()
        get_settings.cache_clear()
        assert calls == ["rq"]


# --- 4. the partial expression index --------------------------------------------------


def _migration():  # noqa: ANN202
    path = ROOT / "alembic" / "versions" / "proof_0002_reviews_proof_open_index.py"
    spec = importlib.util.spec_from_file_location("proof_0002", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run_migration(step: str) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from ido.db.session import get_engine

    module = _migration()
    with get_engine().connect() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx):
            getattr(module, step)()
        conn.commit()


def _index_names(session) -> set[str]:
    session.commit()
    if session.get_bind().dialect.name == "postgresql":
        sql = "SELECT indexname FROM pg_indexes WHERE tablename = 'reviews'"
    else:  # the inspector leaves expression indexes out on SQLite
        sql = "SELECT name FROM sqlite_master WHERE type = 'index' AND tbl_name = 'reviews'"
    return {str(r[0]) for r in session.execute(text(sql))}


class TestIndex:
    def test_migration_is_the_single_head(self) -> None:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        cfg = Config(str(ROOT / "alembic.ini"))
        cfg.set_main_option("script_location", str(ROOT / "alembic"))
        script = ScriptDirectory.from_config(cfg)
        heads = script.get_heads()
        assert len(heads) == 1, heads  # `alembic upgrade head` applies the index
        below = {r.revision for r in script.iterate_revisions(heads[0], "base")}
        assert {"proof_0002", "prodfix_0003"} <= below

    def test_upgrade_creates_it_downgrade_drops_it(self, db_session) -> None:
        _run_migration("upgrade")
        _run_migration("upgrade")  # idempotent (IF NOT EXISTS)
        assert tuple(s.strip(" '") for s in _migration().STATES.split(",")) == jobs.INDEXED_STATES
        assert "ix_reviews_proof_open" in _index_names(db_session)
        _run_migration("downgrade")
        assert "ix_reviews_proof_open" not in _index_names(db_session)

    def test_the_sweep_query_uses_it(self, db_session) -> None:
        _run_migration("upgrade")
        bind = db_session.get_bind()
        for states in (jobs.OPEN_STATES, (jobs.SWEPT,)):
            stmt = (
                select(Review.id)
                .where(jobs._state_filter(db_session, states), Review.id > 0)
                .order_by(Review.id)
            )
            sql = str(stmt.compile(bind, compile_kwargs={"literal_binds": True}))
            if bind.dialect.name == "postgresql":
                db_session.execute(text("SET LOCAL enable_seqscan = off"))
                plan = " ".join(r[0] for r in db_session.execute(text("EXPLAIN " + sql)))
            else:
                plan = " ".join(
                    str(r[-1]) for r in db_session.execute(text("EXPLAIN QUERY PLAN " + sql))
                )
            assert "ix_reviews_proof_open" in plan, plan
            db_session.rollback()

    def test_expression_matches_the_migration(self) -> None:
        m = _migration()
        assert jobs.proof_state_sql("postgresql") == m.PG_EXPR
        assert jobs.proof_state_sql("sqlite") == m.SQLITE_EXPR

    @pytest.mark.skipif(not _PG_URL, reason="Postgres only (IDO_TEST_POSTGRES_URL)")
    def test_postgres_builds_it_concurrently(self, db_session) -> None:
        _run_migration("upgrade")
        row = db_session.execute(
            text(
                "SELECT i.indisvalid, pg_get_indexdef(i.indexrelid) FROM pg_index i "
                "JOIN pg_class c ON c.oid = i.indexrelid WHERE c.relname = 'ix_reviews_proof_open'"
            )
        ).one()
        assert row[0] is True and "#>>" in row[1] and "WHERE" in row[1]


# --- 5. bounded sweeps; GitHub edits only on proof workers ----------------------------


class TestBoundedSweep:
    def test_at_most_n_rows_per_sweep(self, db_session, proof_queue) -> None:
        gh = _github()
        first = _posted_review(db_session, gh, [_gated(0)])
        _set_proof(db_session, first, state="enqueue_failed")
        _extra_reviews(db_session, first, 24)
        s = _settings()
        assert s.proof_sweep_max_rows == 20
        assert len(_sweep(db_session, gh, settings=s, wall=lambda: 1e12)) == 20
        assert len(_sweep(db_session, gh, settings=s, wall=lambda: 1e12)) == 5
        assert _sweep(db_session, gh, settings=s, wall=lambda: 1e12) == []
        states = {r.models["proof"]["state"] for r in db_session.scalars(select(Review))}
        assert states == {"failed"}

    def test_time_cap_stops_the_sweep(self, db_session, proof_queue) -> None:
        gh = _github()
        first = _posted_review(db_session, gh, [_gated(0)])
        _set_proof(db_session, first, state="enqueue_failed")
        _extra_reviews(db_session, first, 4)
        clock = _Clock()

        def ticking() -> float:
            clock.now += 4.0  # every check costs 4 s
            return clock.now

        s = _settings(proof_sweep_max_seconds=10.0)
        closed = _sweep(db_session, gh, settings=s, wall=lambda: 1e12, clock=ticking)
        assert 0 < len(closed) < 5

    def test_review_worker_flips_state_only_proof_worker_reports(
        self, db_session, proof_queue
    ) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        _set_proof(db_session, review, state="running", started_at=1.0)
        n = len(gh.calls)
        assert _sweep(db_session, gh, wall=lambda: 1e12, edits=False) == [review.id]
        assert _state(db_session, review) == "swept" and len(gh.calls) == n
        assert "are running" in _summary(gh, review)
        # a late job never revives a swept row
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert meta["state"] == "swept" and len(gh.calls) == n
        # the next proof-worker sweep reports it
        assert _sweep(db_session, gh, wall=lambda: 1e12) == []
        assert _state(db_session, review) == "failed"
        assert "did not finish" in _summary(gh, review)

    def test_only_a_proof_queue_worker_makes_edits(self) -> None:
        from ido.queue.worker import serves_proof_queue

        class W:
            def __init__(self, names: list[str]) -> None:
                self.names = names

            def queue_names(self) -> list[str]:
                return self.names

        s = _settings()
        assert serves_proof_queue(W(["proof"]), s)  # type: ignore[arg-type]
        assert not serves_proof_queue(W(["review", "fix"]), s)  # type: ignore[arg-type]


# --- 6. suspended / removed installations and tenants --------------------------------


class TestInactive:
    @pytest.mark.parametrize("what", ["suspended", "removed", "tenant", "repo"])
    def test_db_fixed_no_github_call(self, db_session, proof_queue, what: str) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        inst = db_session.scalar(select(Installation))
        if what in ("suspended", "removed"):
            inst.status = what
        elif what == "tenant":
            db_session.add(Tenant(installation_id=inst.id, name="org", status="removed"))
        else:
            db_session.scalar(select(Repository)).is_active = False
        db_session.commit()
        _set_proof(db_session, review, state="running", started_at=1.0)
        n = len(gh.calls)
        built: list[int] = []

        def github_for(_s, r: Review) -> object:  # noqa: ANN001
            built.append(r.id)
            return gh

        closed = jobs.sweep_stale_proofs(
            db_session, settings=_settings(), github_for=github_for, wall=lambda: 1e12
        )
        assert closed == [review.id] and _state(db_session, review) == "failed"
        assert len(gh.calls) == n and built == []
        assert "are running" in _summary(gh, review)
        assert "proof_summary_skipped_inactive" in _actions(db_session)

    def test_active_tenant_is_reported(self, db_session, proof_queue) -> None:
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        inst = db_session.scalar(select(Installation))
        db_session.add(Tenant(installation_id=inst.id, name="org", status="active"))
        db_session.commit()
        assert jobs.inactive_reason(db_session, review) == ""


# --- 7. the head re-check respects the RQ timeout -------------------------------------


class TestRecheckTime:
    def test_stage_keeps_a_reserve(self) -> None:
        assert jobs.recheck_reserve(300.0) == jobs.RECHECK_RESERVE_S
        assert jobs.recheck_reserve(30.0) == 3.0

    def test_recheck_skipped_when_time_is_short(self, db_session, monkeypatch, proof_queue) -> None:
        """The proofs used all the time RQ allows: the head is not re-read,
        the job still writes "done" and the final count."""
        _scripted_sandbox(monkeypatch)
        clock = _Clock()
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        llm = _proof_llm()
        real_edit = gh.update_review_comment

        def slow_edit(*a, **kw):  # noqa: ANN002, ANN003, ANN202
            out = real_edit(*a, **kw)
            clock.now = 300.0 + jobs.RQ_TIMEOUT_EXTRA_S - 10  # 10 s before RQ ends it
            gh._pull = {"number": 3, "head": {"sha": NEWER}}  # the PR moves on
            return out

        monkeypatch.setattr(gh, "update_review_comment", slow_edit)
        pulls_before = sum(c["op"] == "get_pull" for c in gh.calls)
        meta = jobs.run_proof_job_with(
            db_session,
            review_id=review.id,
            github=gh,
            client=llm,
            settings=_settings(),
            clock=clock,
        )
        assert meta["state"] == "done"
        assert "proof_head_recheck_skipped" in _actions(db_session)
        assert "Proof tests finished" in _summary(gh, review)
        # the comment stays labelled as of the reviewed head: the head was
        # read once (just before the edit), never again
        assert NEWER[:7] not in " ".join(_bodies(gh))
        assert sum(c["op"] == "get_pull" for c in gh.calls) - pulls_before == 1

    def test_recheck_runs_with_time_left(self, db_session, monkeypatch, proof_queue) -> None:
        _scripted_sandbox(monkeypatch)
        gh = _github()
        review = _posted_review(db_session, gh, [_gated(0)])
        meta = jobs.run_proof_job_with(
            db_session, review_id=review.id, github=gh, client=_proof_llm(), settings=_settings()
        )
        assert meta["state"] == "done"
        assert "proof_head_recheck_skipped" not in _actions(db_session)

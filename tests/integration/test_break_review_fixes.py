"""Review of PR #47 (docs/BREAK_REPORT.md): the fixes of the red-team branch, broken again.

Every test here fails without its fix.
"""

from __future__ import annotations

import json
import re

import pytest

from ido.db.models import Review, ReviewJob
from ido.github.fake import FakeGitHubClient
from ido.llm.client import LiteLLMClient
from ido.llm.router import ModelRouter
from tests.integration.test_break_reliability import FILES, PULL, _job


@pytest.fixture(autouse=True)
def _quiet(monkeypatch) -> None:
    monkeypatch.setenv("IDO_CONTEXT_SURROUNDING_LINES", "0")
    monkeypatch.setattr("ido.review.incremental.queued_in_redis", lambda jid, **_: False)
    from ido.core.config import get_settings

    get_settings.cache_clear()


INVALID_FINDING = {
    "file_path": "src/app.py",
    "line_start": 2,
    "line_end": 2,
    "category": "not-a-category",  # every item invalid: a PR can prompt for this
    "severity": "high",
    "title": "Something bad",
    "description": "d",
    "evidence": ["import sys"],
    "confidence": 0.9,
}


def _real_salvage_client(answer_for) -> LiteLLMClient:
    """The REAL LiteLLMClient (salvage + re-ask) over litellm's mock_response: no network."""
    import litellm

    def completion(**kwargs):
        system = kwargs["messages"][0]["content"]
        return litellm.completion(**{**kwargs, "mock_response": json.dumps(answer_for(system))})

    return LiteLLMClient(
        model="openai/gpt-4o-mini",
        api_key="k",
        cache=False,
        completion=completion,
        sleep=lambda _s: None,
    )


def _answer(system: str) -> dict:
    if "TriageAgent" in system:
        return {"pr_type": "code", "run_specialists": ["correctness"]}
    if "VerifierAgent" in system:
        return {"verdicts": []}
    if "JudgeAgent" in system or "judge" in system.lower() and "Specialist" not in system:
        return {"summary": "judge", "decisions": []}
    return {"findings": [INVALID_FINDING, dict(INVALID_FINDING, line_start=3, line_end=3)]}


class TestEveryItemInvalid:
    @pytest.mark.parametrize("pipeline", ["single", "multi"])
    def test_is_incomplete_not_found_nothing_and_never_green(
        self, db_session, monkeypatch, pipeline
    ) -> None:
        from ido.core.config import get_settings
        from ido.review.jobs import run_review_job

        monkeypatch.setenv("IDO_CHECK_RUN_ENABLED", "true")
        monkeypatch.setenv("IDO_PIPELINE", pipeline)
        get_settings.cache_clear()
        job = _job(db_session)
        gh = FakeGitHubClient(pull=PULL, files=FILES)
        client = _real_salvage_client(_answer)
        monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(client))
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)
        run_review_job(str(job.id))

        db_session.expire_all()
        review = db_session.query(Review).filter(Review.review_job_id == job.id).one()
        assert review.models["degraded"] == "partial"
        assert "found nothing worth your time" not in review.summary
        assert "not a complete review" in review.summary
        (check,) = [c for c in gh.calls if c["op"] == "create_check_run"]
        assert check["conclusion"] == "failure"
        assert check["output"]["title"].startswith("Ido: review incomplete")
        assert db_session.get(ReviewJob, job.id).status == "succeeded"


def test_usage_counts_dropped_items() -> None:
    from ido.llm.schema import ReviewerOutput

    client = _real_salvage_client(lambda s: {"findings": [INVALID_FINDING]})
    parsed, usage = client.structured(system="s", user="u", schema=ReviewerOutput)
    assert parsed.findings == []
    assert usage.dropped_items == 1 and usage.repaired is True


# -- 5. webhook payload shape is checked BEFORE ingest --------------------------


@pytest.fixture
def webhook_client(monkeypatch: pytest.MonkeyPatch, db_session):
    from fastapi.testclient import TestClient

    enqueued: list[str] = []
    monkeypatch.setattr("ido.review.ingest.enqueue_review_job", lambda j: enqueued.append(j))
    from ido.api.app import app

    with TestClient(app, raise_server_exceptions=False) as c:
        yield c, enqueued


def _signed(payload: dict, delivery: str = "d-shape") -> tuple[bytes, dict]:
    from ido.github.webhook import compute_signature

    body = json.dumps(payload).encode()
    return body, {
        "Content-Type": "application/json",
        "X-GitHub-Event": "pull_request",
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": compute_signature("test-secret", body),
    }


class TestWebhookShape:
    def test_a_ghost_author_is_reviewed_not_rejected(
        self, webhook_client, golden_webhook, db_session
    ) -> None:
        from ido.db.models import PullRequest

        c, enqueued = webhook_client
        payload = json.loads(json.dumps(golden_webhook))
        payload["pull_request"]["user"] = None  # the PR's author deleted their account
        body, headers = _signed(payload)
        resp = c.post("/api/webhooks/github", content=body, headers=headers)
        assert resp.status_code == 202, resp.text
        assert len(enqueued) == 1
        db_session.expire_all()
        pr = db_session.query(PullRequest).one()
        assert pr.author_login == "ghost" and pr.author_github_id is None

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda p: p["installation"].update(id="12"),
            lambda p: p["repository"].pop("full_name"),
            lambda p: p["pull_request"].update(number=None),
            lambda p: p["pull_request"].update(head="abc"),
            lambda p: p.update(pull_request=[]),
        ],
    )
    def test_wrong_shape_is_400_and_records_nothing(
        self, webhook_client, golden_webhook, db_session, mutate
    ) -> None:
        from ido.db.models import Delivery

        c, enqueued = webhook_client
        payload = json.loads(json.dumps(golden_webhook))
        mutate(payload)
        body, headers = _signed(payload)
        resp = c.post("/api/webhooks/github", content=body, headers=headers)
        assert resp.status_code == 400
        assert enqueued == []
        db_session.expire_all()
        assert db_session.query(Delivery).count() == 0  # GitHub may redeliver a fixed one

    @pytest.mark.parametrize("exc", [KeyError("x"), TypeError("x"), AttributeError("x")])
    def test_a_bug_inside_ingest_is_500_and_logged(
        self, webhook_client, golden_webhook, monkeypatch, caplog, exc
    ) -> None:
        c, enqueued = webhook_client

        def boom(*a, **k):
            raise exc

        monkeypatch.setattr("ido.review.ingest.upsert_pull_request", boom)
        body, headers = _signed(json.loads(json.dumps(golden_webhook)))
        with caplog.at_level("ERROR", logger="ido.api.webhooks"):
            resp = c.post("/api/webhooks/github", content=body, headers=headers)
        assert resp.status_code == 500  # a real error, never hidden as "malformed"
        assert any(r.exc_info for r in caplog.records if r.name == "ido.api.webhooks")
        assert enqueued == []


# -- 6. RQ calls on_failure on every failed attempt -----------------------------


class TestDeathOnlyOnTheLastAttempt:
    def test_a_failed_attempt_with_retries_left_is_not_dead(self, db_session, monkeypatch) -> None:
        from types import SimpleNamespace

        from ido.db.models import AuditEvent, JobStatus
        from ido.review.jobs import on_review_job_death

        notes: list = []
        monkeypatch.setattr("ido.review.jobs._post_failure_note", lambda s, j: notes.append(j.id))
        job = _job(db_session)
        job.status = JobStatus.failed.value
        db_session.commit()

        for left in (2, 1):  # RQ 2.12: the callback runs before retries_left is consumed
            attempt = SimpleNamespace(args=[str(job.id)], retries_left=left)
            on_review_job_death(attempt, None, RuntimeError, RuntimeError("boom"), None)
            db_session.expire_all()
            assert db_session.get(ReviewJob, job.id).status == JobStatus.failed.value
            assert notes == []

        last = SimpleNamespace(args=[str(job.id)], retries_left=0)
        on_review_job_death(last, None, RuntimeError, RuntimeError("boom"), None)
        db_session.expire_all()
        assert db_session.get(ReviewJob, job.id).status == JobStatus.dead.value
        assert notes == [job.id]
        dead = db_session.query(AuditEvent).filter(AuditEvent.action == "job_dead").count()
        assert dead == 1

    def test_no_retry_configured_is_the_last_attempt(self, db_session, monkeypatch) -> None:
        from types import SimpleNamespace

        from ido.db.models import JobStatus
        from ido.review.jobs import on_review_job_death

        monkeypatch.setattr("ido.review.jobs._post_failure_note", lambda s, j: None)
        job = _job(db_session)
        on_review_job_death(
            SimpleNamespace(args=[str(job.id)], retries_left=None), None, None, None, None
        )
        db_session.expire_all()
        assert db_session.get(ReviewJob, job.id).status == JobStatus.dead.value


# -- 7. options already in IDO_DATABASE_URL are kept ----------------------------


class TestDatabaseUrlOptions:
    def test_url_options_are_merged_not_replaced(self) -> None:
        from ido.db.session import connect_args

        args = connect_args("postgresql+psycopg://u:p@db/ido?options=-csearch_path%3Dapp")
        assert args["options"] == "-c statement_timeout=60000 -csearch_path=app"

    def test_url_statement_timeout_and_connect_timeout_win(self) -> None:
        from ido.db.session import connect_args

        args = connect_args(
            "postgresql+psycopg://u:p@db/ido?connect_timeout=2"
            "&options=-c%20statement_timeout%3D5000"
        )
        assert "connect_timeout" not in args  # the URL's own value is used
        # the URL's -c comes last, and the last setting wins in Postgres
        assert args["options"].endswith("-c statement_timeout=5000")

    def test_off_keeps_the_url_untouched(self, monkeypatch) -> None:
        from ido.core.config import get_settings
        from ido.db.session import connect_args

        monkeypatch.setenv("IDO_DB_STATEMENT_TIMEOUT_MS", "0")  # PgBouncer / Supavisor
        get_settings.cache_clear()
        assert "options" not in connect_args("postgresql+psycopg://u:p@db/ido?options=-cx%3D1")


# -- 8. /api/v1 body cap holds for chunked bodies ---------------------------------


class TestApiBodyCap:
    def _client(self):
        from fastapi.testclient import TestClient

        from ido.api.app import app

        return TestClient(app, raise_server_exceptions=False)

    def test_chunked_body_over_the_cap_is_413_before_auth(self, db_session) -> None:
        sent: list[int] = []

        def stream():
            for _ in range(200):  # 200 KB, no Content-Length; the cap is 64 KB
                sent.append(1)
                yield b"x" * 1024

        with self._client() as c:
            resp = c.post(
                "/api/v1/findings/1/resolve",
                content=stream(),
                headers={"Content-Type": "application/json"},
            )
        assert resp.status_code == 413, resp.text
        assert resp.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
        assert resp.headers["X-Content-Type-Options"] == "nosniff"
        assert sent  # (the test client buffers the stream; the app reads at most 64 KB)

    def test_small_chunked_body_still_reaches_the_route(self, db_session) -> None:
        def stream():
            yield b'{"resolution": '
            yield b'"RESOLVED"}'

        with self._client() as c:
            resp = c.post(
                "/api/v1/findings/1/resolve",
                content=stream(),
                headers={"Content-Type": "application/json"},
            )
        assert resp.status_code == 401  # passed the cap; no key -> the route's auth

    def test_lying_content_length_is_413(self, db_session) -> None:
        with self._client() as c:
            resp = c.post(
                "/api/v1/findings/1/resolve",
                content=b"{}",
                headers={"Content-Type": "application/json", "Content-Length": "999999"},
            )
        assert resp.status_code == 413


# -- 10. pre-post claim: a forced /ido review and a webhook job never both post --------

UNUSED = {
    "file_path": "src/app.py",
    "line_start": 2,
    "line_end": 2,
    "category": "style",
    "severity": "low",
    "title": "Unused import sys",
    "description": "sys is imported but never used.",
    "evidence": ["import sys"],
    "confidence": 0.9,
}


def _same_head_job(session, pr_id: int, trigger: str) -> ReviewJob:
    from tests.integration.test_break_reliability import SHA

    job = ReviewJob(pull_request_id=pr_id, trigger=trigger, commit_sha=SHA)
    session.add(job)
    session.commit()
    return job


def _posts(gh: FakeGitHubClient) -> list[dict]:
    return [c for c in gh.calls if c["op"] == "post_review"]


def _wire_fake(monkeypatch, gh) -> None:
    from ido.llm.client import FakeLLM

    def selector(call: dict) -> dict:
        system = call["system"]
        if "TriageAgent" in system:
            return {"pr_type": "code", "run_specialists": ["correctness"]}
        if "VerifierAgent" in system:
            n = len(re.findall(r"### \d+\. F-", call["user"]))
            return {
                "verdicts": [
                    {"index": i, "verdict": "CONFIRMED", "justification": "ok"}
                    for i in range(1, n + 1)
                ]
            }
        if "JudgeAgent" in system:
            return {"summary": "judge", "decisions": []}
        return {"findings": [UNUSED], "summary": "s"}

    llm = FakeLLM(selector=selector)
    monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(llm))
    monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)


class TestPostClaim:
    @pytest.mark.parametrize("pipeline", ["single", "multi"])
    def test_forced_review_during_the_webhook_post_does_not_double_post(
        self, db_session, monkeypatch, pipeline
    ) -> None:
        from ido.core.config import get_settings
        from ido.review.jobs import run_review_job

        monkeypatch.setenv("IDO_PIPELINE", pipeline)
        get_settings.cache_clear()
        webhook = _job(db_session)
        forced = _same_head_job(db_session, webhook.pull_request_id, "manual")
        gh = FakeGitHubClient(pull=PULL, files=FILES)
        _wire_fake(monkeypatch, gh)
        real_post = gh.post_review
        nested: list[str] = []

        def post_while_the_other_runs(*a, **k):
            if not nested:
                # the webhook review is mid-post: a writer's /ido review runs now
                nested.append("forced")
                run_review_job(str(forced.id))
            return real_post(*a, **k)

        monkeypatch.setattr(gh, "post_review", post_while_the_other_runs)
        run_review_job(str(webhook.id))

        assert nested == ["forced"]
        assert len(_posts(gh)) == 1  # one review on GitHub, not two
        db_session.expire_all()
        rows = db_session.query(Review).order_by(Review.id).all()
        assert sorted(r.status for r in rows) == ["posted", "skipped"]

    def test_a_stale_claim_is_reclaimed(self, db_session, monkeypatch) -> None:
        from datetime import timedelta

        from ido.db.models import AuditEvent, utcnow_naive
        from ido.review.jobs import run_review_job
        from tests.integration.test_break_reliability import SHA

        job = _job(db_session)
        dead = _same_head_job(db_session, job.pull_request_id, "webhook")
        crashed = Review(
            review_job_id=dead.id,
            pull_request_id=job.pull_request_id,
            commit_sha=SHA,
            status="posting",
            claimed_at=utcnow_naive() - timedelta(hours=2),  # the worker was killed
        )
        db_session.add(crashed)
        db_session.commit()
        gh = FakeGitHubClient(pull=PULL, files=FILES)
        _wire_fake(monkeypatch, gh)

        run_review_job(str(job.id))

        assert len(_posts(gh)) == 1
        db_session.expire_all()
        assert db_session.get(Review, crashed.id).status == "failed"
        assert db_session.query(AuditEvent).filter_by(action="post_claim_reclaimed").count() == 1

    def test_a_live_claim_blocks_the_second_post(self, db_session, monkeypatch) -> None:
        from ido.db.models import utcnow_naive
        from ido.review.jobs import run_review_job
        from tests.integration.test_break_reliability import SHA

        job = _job(db_session)
        other = _same_head_job(db_session, job.pull_request_id, "manual")
        db_session.add(
            Review(
                review_job_id=other.id,
                pull_request_id=job.pull_request_id,
                commit_sha=SHA,
                status="posting",
                claimed_at=utcnow_naive(),
            )
        )
        db_session.commit()
        gh = FakeGitHubClient(pull=PULL, files=FILES)
        _wire_fake(monkeypatch, gh)

        run_review_job(str(job.id))

        assert _posts(gh) == []

    def test_a_failed_post_releases_the_claim_for_the_retry(self, db_session, monkeypatch) -> None:
        from ido.github.client import GitHubError
        from ido.review.jobs import run_review_job

        job = _job(db_session)
        gh = FakeGitHubClient(pull=PULL, files=FILES)
        _wire_fake(monkeypatch, gh)
        real_post = gh.post_review
        fail = [True]

        def flaky(*a, **k):
            if fail.pop() if fail else False:
                raise GitHubError(403, "secondary rate limit")  # refused: nothing created
            return real_post(*a, **k)

        monkeypatch.setattr(gh, "post_review", flaky)
        with pytest.raises(GitHubError):
            run_review_job(str(job.id))
        db_session.expire_all()
        assert [r.status for r in db_session.query(Review).all()] == ["failed"]
        run_review_job(str(job.id))  # the RQ retry
        assert len(_posts(gh)) == 1

    def test_the_unique_index_refuses_a_second_claim(self, db_session) -> None:
        from sqlalchemy.exc import IntegrityError

        from tests.integration.test_break_reliability import SHA

        job = _job(db_session)
        for status in ("posting", "posting"):
            db_session.add(
                Review(
                    review_job_id=job.id,
                    pull_request_id=job.pull_request_id,
                    commit_sha=SHA,
                    status=status,
                )
            )
        with pytest.raises(IntegrityError):
            db_session.commit()
        db_session.rollback()


def _claim_migration():
    import importlib.util
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    path = root / "alembic" / "versions" / "review_0001_post_claim.py"
    spec = importlib.util.spec_from_file_location("review_0001", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _migrate(step: str) -> None:
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    from ido.db.session import get_engine

    # the way alembic/env.py runs it: a fresh connection with no outer
    # transaction, and the migration context owning the transaction, so the
    # Postgres autocommit_block can commit it and run CONCURRENTLY outside it
    engine = get_engine()
    engine.dispose()  # no pooled connection still holding a lock on `reviews`
    with engine.connect() as conn:
        ctx = MigrationContext.configure(conn)
        with Operations.context(ctx), ctx.begin_transaction():
            getattr(_claim_migration(), step)()
        if conn.in_transaction():  # sqlite: non-transactional DDL, autobegun
            conn.commit()


def test_claim_migration_down_and_up(db_session) -> None:
    from sqlalchemy import inspect, text

    def state() -> tuple[set[str], set[str]]:
        db_session.commit()
        bind = db_session.get_bind()
        if bind.dialect.name == "sqlite":
            sql = "SELECT name FROM sqlite_master WHERE type='index' AND tbl_name='reviews'"
            names = {str(r[0]) for r in db_session.execute(text(sql))}
        else:
            names = {str(i["name"]) for i in inspect(bind).get_indexes("reviews")}
        cols = {c["name"] for c in inspect(bind).get_columns("reviews")}
        return names, cols

    names, cols = state()
    assert "ix_reviews_post_claim_unique" in names and "claimed_at" in cols
    _migrate("downgrade")
    names, cols = state()
    assert "ix_reviews_posted_unique" in names and "ix_reviews_post_claim_unique" not in names
    assert "claimed_at" not in cols
    _migrate("upgrade")
    _migrate("upgrade")  # idempotent
    names, cols = state()
    assert "ix_reviews_post_claim_unique" in names and "ix_reviews_posted_unique" not in names
    assert "claimed_at" in cols

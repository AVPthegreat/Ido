"""Break fix2 (review of PR #47, R2-R5): Redis time under the start lock, the
rightmost X-Forwarded-For entry, the rate limiter's circuit breaker, and a
STOPPED RQ job is dead even with retries left."""

from __future__ import annotations

import socket
import threading
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest

from ido.db.models import JobStatus, ReviewJob, utcnow_naive
from tests.integration.test_break_reliability import _job

# -- R2: Redis status reads under the per-PR lock share one short budget ------------


def _newer_jobs(db_session, base: ReviewJob, n: int) -> list[ReviewJob]:
    out = []
    for i in range(n):
        j = ReviewJob(
            pull_request_id=base.pull_request_id,
            trigger="webhook",
            commit_sha=f"{i:040d}",
            enqueued_at=utcnow_naive() + timedelta(seconds=i + 1),
        )
        db_session.add(j)
        out.append(j)
    db_session.commit()
    return out


def test_superseded_by_spends_at_most_the_redis_budget(db_session, monkeypatch) -> None:
    from ido.review import incremental

    job = _job(db_session)
    job.enqueued_at = utcnow_naive() - timedelta(minutes=1)
    db_session.commit()
    _newer_jobs(db_session, job, 5)
    asked: list[float] = []

    def slow_redis(jid, *, timeout: float) -> bool:
        asked.append(timeout)
        time.sleep(timeout)  # a hung Redis uses every bit of what it is given
        return False

    monkeypatch.setattr(incremental, "queued_in_redis", slow_redis)
    started = time.monotonic()
    assert incremental.superseded_by(db_session, job) is None
    elapsed = time.monotonic() - started
    assert asked and sum(asked) <= incremental.REDIS_BUDGET_SECONDS + 0.01
    assert elapsed < incremental.REDIS_BUDGET_SECONDS + 0.4  # was 5 x 4 s


def test_queued_in_redis_honours_its_timeout_against_a_silent_server() -> None:
    """A Redis that accepts and never answers: bounded by `timeout`, answers False."""
    from ido.core.config import get_settings
    from ido.review.incremental import queued_in_redis

    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    held: list[socket.socket] = []
    stop = threading.Event()

    def accept() -> None:
        server.settimeout(0.1)
        while not stop.is_set():
            try:
                held.append(server.accept()[0])  # accept, never reply
            except OSError:
                continue

    t = threading.Thread(target=accept, daemon=True)
    t.start()
    mp = pytest.MonkeyPatch()
    try:
        mp.setenv("IDO_REDIS_URL", f"redis://127.0.0.1:{server.getsockname()[1]}/0")
        get_settings.cache_clear()
        started = time.monotonic()
        assert queued_in_redis("00000000-0000-0000-0000-000000000000", timeout=0.3) is False
        assert time.monotonic() - started < 1.0
    finally:
        stop.set()
        t.join(timeout=2)
        for c in held:
            c.close()
        server.close()
        mp.undo()
        get_settings.cache_clear()


# -- R3: the rightmost X-Forwarded-For entry -----------------------------------------


def _req(peer: str, headers: dict[str, str]):
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers)


class TestTrustedHeaderIp:
    def test_rightmost_entry_wins(self) -> None:
        from ido.api.v1.ratelimit import client_ip

        # the client forged "1.1.1.1"; nginx appended the address it saw
        req = _req("10.0.0.1", {"x-forwarded-for": "1.1.1.1, 203.0.113.7"})
        assert client_ip(req, "x-forwarded-for") == "203.0.113.7"  # type: ignore[arg-type]

    def test_garbage_falls_back_to_the_socket_peer(self) -> None:
        from ido.api.v1.ratelimit import client_ip

        for value in ("not-an-ip", "1.2.3.4:5678", "", " , "):
            req = _req("10.0.0.1", {"x-forwarded-for": value})
            assert client_ip(req, "x-forwarded-for") == "10.0.0.1"  # type: ignore[arg-type]

    def test_ipv6_is_normalised(self) -> None:
        from ido.api.v1.ratelimit import trusted_header_ip

        req = _req("10.0.0.1", {"x-real-ip": "2001:DB8::1"})
        assert trusted_header_ip(req, "x-real-ip") == "2001:db8::1"  # type: ignore[arg-type]

    def test_repeated_header_lines_use_the_last_one(self) -> None:
        from starlette.datastructures import Headers

        from ido.api.v1.ratelimit import trusted_header_ip

        headers = Headers(
            raw=[(b"x-forwarded-for", b"6.6.6.6"), (b"x-forwarded-for", b"198.51.100.2")]
        )
        req = SimpleNamespace(client=None, headers=headers)
        assert trusted_header_ip(req, "x-forwarded-for") == "198.51.100.2"  # type: ignore[arg-type]

    def test_a_forged_leftmost_entry_cannot_dodge_the_auth_failure_limit(
        self, db_session, monkeypatch
    ) -> None:
        from fastapi.testclient import TestClient

        from ido.api.app import app
        from ido.api.v1.ratelimit import limiter
        from ido.core.config import get_settings

        monkeypatch.setenv("IDO_API_TRUSTED_IP_HEADER", "x-forwarded-for")
        monkeypatch.setenv("IDO_API_AUTH_FAILURES_PER_MINUTE", "3")
        get_settings.cache_clear()
        limiter.reset()
        try:
            with TestClient(app) as c:
                codes = [
                    c.get(
                        "/api/v1/repositories",
                        headers={
                            "Authorization": "Bearer ido_forged",
                            # a new forged address each time; the proxy's entry is fixed
                            "X-Forwarded-For": f"10.9.{i}.1, 203.0.113.50",
                        },
                    ).status_code
                    for i in range(5)
                ]
        finally:
            limiter.reset()
        assert codes[:3] == [401, 401, 401] and codes[3:] == [429, 429]


# -- R4: circuit breaker -------------------------------------------------------------


class _CountingDownRedis:
    def __init__(self) -> None:
        self.calls = 0

    def hit(self, key: str, limit: int) -> float | None:
        self.calls += 1
        raise ConnectionError("redis down")

    def reset(self) -> None:
        pass


def test_breaker_skips_redis_after_a_failure(monkeypatch) -> None:
    from ido.api.v1 import ratelimit

    clock = [1000.0]
    monkeypatch.setattr(ratelimit.time, "monotonic", lambda: clock[0])
    primary = _CountingDownRedis()
    lim = ratelimit.FallbackLimiter(primary, ratelimit.SlidingWindowLimiter())
    for _ in range(20):
        lim.hit("k", 100)
    assert primary.calls == 1  # one timeout, then the in-memory window only
    clock[0] += ratelimit.BREAKER_SECONDS + 1
    lim.hit("k", 100)
    assert primary.calls == 2  # tried again after the breaker window


def test_breaker_closed_while_redis_works() -> None:
    from ido.api.v1.ratelimit import FallbackLimiter, SlidingWindowLimiter

    class Up:
        calls = 0

        def hit(self, key: str, limit: int) -> float | None:
            self.calls += 1
            return None

        def reset(self) -> None:
            pass

    up = Up()
    lim = FallbackLimiter(up, SlidingWindowLimiter())
    for _ in range(5):
        assert lim.hit("k", 1) is None  # Redis decides, not the local window
    assert up.calls == 5


# -- R5: a STOPPED job is dead even with retries left ----------------------------------


class _RqJob:
    def __init__(self, job_id: str, retries_left: int, status: str) -> None:
        self.args = [job_id]
        self.retries_left = retries_left
        self._status = status

    def get_status(self, refresh: bool = True) -> str:
        return self._status


def test_stopped_with_retries_left_is_dead(db_session, monkeypatch) -> None:
    from ido.review.jobs import on_review_job_death

    notes: list = []
    monkeypatch.setattr("ido.review.jobs._post_failure_note", lambda s, j: notes.append(j.id))
    job = _job(db_session)
    on_review_job_death(_RqJob(str(job.id), 2, "stopped"), None, RuntimeError, RuntimeError(), None)
    db_session.expire_all()
    assert db_session.get(ReviewJob, job.id).status == JobStatus.dead.value
    assert notes == [job.id]


def test_failed_with_retries_left_still_waits(db_session, monkeypatch) -> None:
    from ido.review.jobs import on_review_job_death

    monkeypatch.setattr("ido.review.jobs._post_failure_note", lambda s, j: None)
    job = _job(db_session)
    on_review_job_death(_RqJob(str(job.id), 2, "failed"), None, RuntimeError, RuntimeError(), None)
    db_session.expire_all()
    assert db_session.get(ReviewJob, job.id).status != JobStatus.dead.value


def test_status_read_error_uses_the_cached_status(db_session, monkeypatch) -> None:
    from ido.review.jobs import on_review_job_death

    monkeypatch.setattr("ido.review.jobs._post_failure_note", lambda s, j: None)
    job = _job(db_session)
    rq_job = _RqJob(str(job.id), 1, "stopped")

    def broken(refresh: bool = True) -> str:
        raise ConnectionError("redis down")

    rq_job.get_status = broken  # type: ignore[method-assign]
    on_review_job_death(rq_job, None, RuntimeError, RuntimeError(), None)
    db_session.expire_all()
    assert db_session.get(ReviewJob, job.id).status == JobStatus.dead.value


def test_on_stopped_callback_marks_the_job_dead(db_session, monkeypatch) -> None:
    from ido.review.jobs import on_review_job_stopped

    monkeypatch.setattr("ido.review.jobs._post_failure_note", lambda s, j: None)
    job = _job(db_session)
    on_review_job_stopped(_RqJob(str(job.id), 3, "stopped"), None)
    db_session.expire_all()
    row = db_session.get(ReviewJob, job.id)
    assert row.status == JobStatus.dead.value and row.error.startswith("JobStopped")


def test_the_review_job_is_enqueued_with_the_stopped_callback(monkeypatch) -> None:
    from ido.queue import enqueue

    seen: dict = {}

    class FakeQueue:
        def __init__(self, *a, **k) -> None:
            pass

        def enqueue(self, *a, **k):
            seen.update(k)
            return SimpleNamespace(id="rq-1")

    monkeypatch.setattr(enqueue, "Queue", FakeQueue)
    enqueue.enqueue_review_job("00000000-0000-0000-0000-000000000001")
    assert seen["on_stopped"] == "ido.review.jobs.on_review_job_stopped"


def test_failure_note_does_not_claim_nothing_was_posted_when_a_post_is_unclear(
    db_session, monkeypatch
) -> None:
    from ido.db.models import Review
    from ido.github.fake import FakeGitHubClient
    from ido.review import jobs
    from tests.integration.test_break_reliability import SHA

    job = _job(db_session)
    db_session.add(
        Review(
            review_job_id=job.id,
            pull_request_id=job.pull_request_id,
            commit_sha=SHA,
            status="posting",
        )
    )
    db_session.commit()
    gh = FakeGitHubClient()
    monkeypatch.setattr("ido.github.client.GitHubClient", lambda **k: gh)
    jobs._post_failure_note(db_session, job)
    body = next(c["body"] for c in gh.calls if c["op"] == "post_issue_comment")
    assert "No findings were posted" not in body and "may still have been posted" in body

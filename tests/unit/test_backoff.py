"""Backoff module: delay rules, retry loop, write semaphore."""

from __future__ import annotations

import threading
import time

import httpx
import pytest

from ido.github.backoff import (
    request_with_backoff,
    retry_delay,
    should_retry,
    write_semaphore,
)


class TestRetryDelay:
    def test_retry_after_header_honored(self) -> None:
        resp = httpx.Response(429, headers={"Retry-After": "7"})
        assert retry_delay(resp, attempt=0) == 7.0

    def test_retry_after_capped(self) -> None:
        resp = httpx.Response(429, headers={"Retry-After": "9999"})
        assert retry_delay(resp, attempt=0) <= 120.0

    def test_rate_limit_reset_unix_ts(self) -> None:
        future = time.time() + 25
        resp = httpx.Response(
            403,
            headers={"X-RateLimit-Reset": str(int(future)), "X-RateLimit-Remaining": "0"},
        )
        delay = retry_delay(resp, attempt=0)
        assert 0 < delay <= 120.0

    def test_exponential_with_jitter(self) -> None:
        for attempt in range(4):
            delay = retry_delay(None, attempt, base=1.0, max_delay=30.0)
            expected = min(1.0 * 2**attempt, 30.0)
            assert 0.5 * expected <= delay <= 1.5 * expected

    def test_should_retry(self) -> None:
        assert should_retry(403) and should_retry(429) and should_retry(503)
        assert not should_retry(404) and not should_retry(400) and not should_retry(200)


class TestRequestWithBackoff:
    def test_success_first_try(self) -> None:
        calls = []
        resp = request_with_backoff(
            lambda: (calls.append(1), httpx.Response(200, json={}))[1], sleep=False
        )
        assert resp.status_code == 200
        assert len(calls) == 1

    def test_retries_until_success_then_returns(self) -> None:
        state = {"n": 0}

        def do():
            state["n"] += 1
            if state["n"] < 3:
                return httpx.Response(429, headers={"Retry-After": "0"})
            return httpx.Response(200, json={"ok": True})

        resp = request_with_backoff(do, sleep=False)
        assert resp.status_code == 200
        assert state["n"] == 3

    def test_exhausts_and_returns_last(self) -> None:
        state = {"n": 0}

        def do():
            state["n"] += 1
            return httpx.Response(503)

        resp = request_with_backoff(do, sleep=False, max_attempts=3)
        assert resp.status_code == 503
        assert state["n"] == 3

    def test_non_retryable_returned_immediately(self) -> None:
        calls = []

        def do():
            calls.append(1)
            return httpx.Response(404)

        assert request_with_backoff(do, sleep=False).status_code == 404
        assert len(calls) == 1


class TestWriteSemaphore:
    def test_caps_concurrency(self) -> None:
        sem = write_semaphore("test-key", limit=2)
        active = 0
        peak = 0
        lock = threading.Lock()
        errors: list[Exception] = []

        def worker() -> None:
            nonlocal active, peak
            try:
                with sem:
                    with lock:
                        active += 1
                        peak = max(peak, active)
                    time.sleep(0.05)
                    with lock:
                        active -= 1
            except Exception as exc:  # pragma: no cover
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors
        assert peak <= 2

    def test_same_key_same_semaphore(self) -> None:
        assert write_semaphore("k1") is write_semaphore("k1")
        assert write_semaphore("k1") is not write_semaphore("k2")


@pytest.mark.parametrize(
    ("status", "expected"),
    [(200, 1), (429, 4)],
)
def test_retry_counts(status: int, expected: int) -> None:
    state = {"n": 0}

    def do():
        state["n"] += 1
        return httpx.Response(status, headers={"Retry-After": "0"} if status == 429 else {})

    request_with_backoff(do, sleep=False)
    assert state["n"] == expected

"""Rate-limit-aware retry/backoff for GitHub calls (plan Section 7/Phase 2).

One place owns every sleep:

  - GitHub says so (`Retry-After` seconds, or `X-RateLimit-Reset` unix ts)
    → sleep exactly that (capped — a bogus huge header must not wedge a worker)
  - otherwise → exponential backoff with jitter: base * 2^n, capped at max

Retries only on 403/429 (rate/secondary limits) and 5xx; 4xx-otherwise is a
real error and raises immediately. A non-idempotent write (creating a PR review)
passes ``retry_server_errors=False``: a 5xx may come AFTER GitHub created the
object, so resending it could post twice; only 403/429 (nothing created) retry.
Per-installation write semaphores cap concurrent mutating calls (GitHub's
secondary limits are per-integration).
"""

from __future__ import annotations

import random
import threading
import time

import httpx

DEFAULT_MAX_ATTEMPTS = 4
DEFAULT_BASE_DELAY = 1.0
DEFAULT_MAX_DELAY = 30.0
DEFAULT_CAP = 120.0  # even an explicit Retry-After longer than this gets capped

RETRYABLE_STATUS = {403, 429, 500, 502, 503, 504}


def retry_delay(
    response: httpx.Response | None,
    attempt: int,
    *,
    base: float = DEFAULT_BASE_DELAY,
    max_delay: float = DEFAULT_MAX_DELAY,
    cap: float = DEFAULT_CAP,
) -> float:
    """Seconds to wait before attempt N+1. Header-directed when present."""
    if response is not None:
        retry_after = response.headers.get("Retry-After")
        if retry_after is not None:
            try:
                delay = float(retry_after)
                if delay <= 0:
                    return 0.0
                return min(delay, cap)
            except ValueError:
                pass  # HTTP-date form is rare; fall through to reset header
        reset = response.headers.get("X-RateLimit-Reset")
        if reset is not None and response.headers.get("X-RateLimit-Remaining") == "0":
            try:
                delay = float(reset) - time.time()
                if delay > 0:
                    return min(delay, cap)
            except ValueError:
                pass
    exponential = min(base * (2**attempt), max_delay)
    return exponential * (0.5 + random.random())  # jitter: 50–150%


RATE_LIMIT_STATUS = {403, 429}  # refused before anything was created


def should_retry(status: int, *, server_errors: bool = True) -> bool:
    if not server_errors:
        return status in RATE_LIMIT_STATUS
    return status in RETRYABLE_STATUS


_write_sems: dict[str, threading.Semaphore] = {}
_write_sems_lock = threading.Lock()


def write_semaphore(key: str, limit: int = 2) -> threading.Semaphore:
    """Per-key (installation) semaphore capping concurrent write calls."""
    with _write_sems_lock:
        sem = _write_sems.get(key)
        if sem is None:
            sem = threading.Semaphore(limit)
            _write_sems[key] = sem
        return sem


def request_with_backoff(
    do_request,  # callable() -> httpx.Response
    *,
    is_write: bool = False,
    sem_key: str | None = None,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS,
    sleep: bool = True,
    retry_server_errors: bool = True,
) -> httpx.Response:
    """Run `do_request` with backoff. Returns the final response (retryable
    status included) — the caller turns >=400 into its own error type.

    `sleep=False` computes delays but doesn't wait (tests).
    """
    sem = write_semaphore(sem_key) if (is_write and sem_key) else None
    response: httpx.Response | None = None
    for attempt in range(max_attempts):
        response = sem_wrap(do_request, sem)
        if not should_retry(response.status_code, server_errors=retry_server_errors):
            return response
        if attempt == max_attempts - 1:
            return response
        delay = retry_delay(response, attempt)
        if sleep and delay > 0:
            time.sleep(delay)
    assert response is not None
    return response


def sem_wrap(do_request, sem):  # noqa: N803
    if sem is None:
        return do_request()
    with sem:
        return do_request()

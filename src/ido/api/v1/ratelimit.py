"""Sliding-window rate limiter for /api/v1 (API Security: "Rate limiting").

Two backends behind one interface, ``hit(key, limit) -> seconds-to-wait | None``:

- ``memory`` (default, ``IDO_API_RATE_LIMIT_BACKEND=memory``): in-process. No
  Redis round trip, right for one API container. With N replicas each keeps its
  own window, so the effective limit multiplies by N.
- ``redis``: one window shared by every replica (a sorted set per key in the
  Redis that already carries the job queue). If Redis cannot be reached the
  limiter falls back to the in-memory window and logs it (at most once a
  minute), so a Redis outage never takes the API down and never lifts the limits
  entirely.

Client IPs (auth-failure and OAuth buckets) come from ``client_ip``: the socket
peer, unless ``IDO_API_TRUSTED_IP_HEADER`` names the header a trusted reverse
proxy sets (same pattern as ``IDO_PRODFIX_TRUSTED_IP_HEADER``). A header is never
trusted unless it is configured: any client can send any header.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from collections import defaultdict, deque
from typing import Any, Protocol

from starlette.requests import Request

from ido.core.config import get_settings

logger = logging.getLogger("ido.api.ratelimit")

REDIS_PREFIX = "ido:rl:"


class Limiter(Protocol):
    def hit(self, key: str, limit: int) -> float | None: ...

    def reset(self) -> None: ...


class SlidingWindowLimiter:
    def __init__(self, window_seconds: float = 60.0) -> None:
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def hit(self, key: str, limit: int) -> float | None:
        """Record one request. None if allowed, else seconds until a slot frees."""
        now = time.monotonic()
        with self._lock:
            q = self._hits[key]
            while q and q[0] <= now - self.window:
                q.popleft()
            if len(q) >= limit:
                return max(0.0, q[0] + self.window - now)
            q.append(now)
            if len(self._hits) > 50_000:  # bound memory under key-spraying
                self._evict(now)
            return None

    def _evict(self, now: float) -> None:
        stale = [k for k, q in self._hits.items() if not q or q[-1] <= now - self.window]
        for k in stale:
            del self._hits[k]

    def reset(self) -> None:
        with self._lock:
            self._hits.clear()


class RedisSlidingWindowLimiter:
    """The same window in Redis, shared by every API replica.

    One MULTI/EXEC per request: drop entries older than the window, add this
    request, count, read the oldest. Over the limit, the request's own entry is
    removed again. Adding before counting means concurrent requests can never be
    admitted over the limit (under heavy contention one may be refused a little
    early, the safe side). Wall-clock seconds, so replicas need roughly synced
    clocks (NTP); the key expires after one idle window.
    """

    def __init__(self, client: Any, window_seconds: float = 60.0) -> None:
        self.client = client
        self.window = window_seconds

    def hit(self, key: str, limit: int) -> float | None:
        now = time.time()
        rkey = REDIS_PREFIX + key
        member = f"{now:.6f}:{uuid.uuid4().hex[:8]}"
        pipe = self.client.pipeline(transaction=True)
        pipe.zremrangebyscore(rkey, 0, now - self.window)
        pipe.zadd(rkey, {member: now})
        pipe.zcard(rkey)
        pipe.zrange(rkey, 0, 0, withscores=True)
        pipe.pexpire(rkey, int(self.window * 1000) + 1000)
        _, _, count, oldest, _ = pipe.execute()
        if int(count) <= limit:
            return None
        self.client.zrem(rkey, member)
        first = float(oldest[0][1]) if oldest else now
        return max(0.0, first + self.window - now)

    def reset(self) -> None:
        for k in self.client.scan_iter(match=REDIS_PREFIX + "*"):
            self.client.delete(k)


class FallbackLimiter:
    """Redis first; the in-memory window when Redis fails (logged, rate limited)."""

    def __init__(self, primary: Limiter, fallback: SlidingWindowLimiter) -> None:
        self.primary = primary
        self.fallback = fallback
        self._last_warning = 0.0

    def hit(self, key: str, limit: int) -> float | None:
        try:
            return self.primary.hit(key, limit)
        except Exception as exc:  # noqa: BLE001 - Redis down must not take the API down
            now = time.monotonic()
            if now - self._last_warning > 60:
                self._last_warning = now
                logger.warning(
                    "rate limiter: Redis unavailable (%s); using the in-process window",
                    type(exc).__name__,
                )
            return self.fallback.hit(key, limit)

    def reset(self) -> None:
        self.fallback.reset()
        try:
            self.primary.reset()
        except Exception:  # noqa: BLE001 - best effort
            logger.debug("rate limiter: could not reset the Redis window", exc_info=True)


class ConfiguredLimiter:
    """The process-wide limiter, picked from settings on first use.

    ``memory`` -> SlidingWindowLimiter; ``redis`` -> FallbackLimiter(Redis, memory).
    ``reset()`` also forgets the backend, so tests that change settings get a
    fresh one."""

    def __init__(self) -> None:
        self._memory = SlidingWindowLimiter()
        self._backend: Limiter | None = None
        self._lock = threading.Lock()

    def _get(self) -> Limiter:
        backend = self._backend
        if backend is None:
            with self._lock:
                if self._backend is None:
                    self._backend = self._build()
                backend = self._backend
        return backend

    def _build(self) -> Limiter:
        settings = get_settings()
        if settings.api_rate_limit_backend != "redis":
            return self._memory
        import redis as redis_lib

        client = redis_lib.Redis.from_url(
            settings.redis_url, socket_timeout=0.5, socket_connect_timeout=0.5
        )
        return FallbackLimiter(RedisSlidingWindowLimiter(client), self._memory)

    def hit(self, key: str, limit: int) -> float | None:
        return self._get().hit(key, limit)

    def reset(self) -> None:
        with self._lock:
            backend, self._backend = self._backend, None
        self._memory.reset()
        if backend is not None and backend is not self._memory:
            backend.reset()

    def use(self, backend: Limiter | None) -> None:
        """Pin a backend (tests); None = pick from settings again."""
        with self._lock:
            self._backend = backend


limiter = ConfiguredLimiter()


def client_ip(request: Request, header: str | None = None) -> str:
    """The caller's IP for per-IP buckets.

    The socket peer, unless a trusted proxy header is configured
    (``IDO_API_TRUSTED_IP_HEADER``, e.g. ``x-real-ip``). Behind a reverse proxy the
    socket peer is the proxy, so without the setting every caller shares one
    bucket; WITH the setting but without a proxy that overwrites the header,
    callers could pick their own bucket, so it is off unless configured. For
    ``X-Forwarded-For`` style lists the first entry is used, which is only safe
    when the proxy replaces (not appends to) the header.
    """
    name = get_settings().api_trusted_ip_header if header is None else header
    if name:
        value = (request.headers.get(name) or "").split(",")[0].strip()
        if value:
            return value[:64]
    return request.client.host if request.client else "unknown"

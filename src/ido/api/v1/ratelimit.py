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

After a Redis failure the limiter stops trying Redis for ``BREAKER_SECONDS``
(circuit breaker): a dead Redis costs one 0.5 s timeout per 30 s, not one per
request.

Client IPs (auth-failure and OAuth buckets) come from ``client_ip``: the socket
peer, unless ``IDO_API_TRUSTED_IP_HEADER`` names the header a trusted reverse
proxy sets (same pattern as ``IDO_PRODFIX_TRUSTED_IP_HEADER``). A header is never
trusted unless it is configured: any client can send any header. For a list
header (``X-Forwarded-For``) the RIGHTMOST entry is used: it is the one the
trusted proxy appended; everything left of it came from the client. A value that
is not an IP address is ignored (socket peer). See docs/configuration.md.
"""

from __future__ import annotations

import ipaddress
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
BREAKER_SECONDS = 30.0  # after a Redis failure, the in-memory window only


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
    """Redis first; the in-memory window when Redis fails (logged, rate limited).

    Circuit breaker: after a failure Redis is skipped for `breaker_seconds`, so
    an unreachable Redis does not add its timeout to every request."""

    def __init__(
        self,
        primary: Limiter,
        fallback: SlidingWindowLimiter,
        *,
        breaker_seconds: float = BREAKER_SECONDS,
    ) -> None:
        self.primary = primary
        self.fallback = fallback
        self.breaker_seconds = breaker_seconds
        self._last_warning = 0.0
        self._open_until = 0.0  # monotonic; Redis is skipped before this

    def hit(self, key: str, limit: int) -> float | None:
        if time.monotonic() < self._open_until:
            return self.fallback.hit(key, limit)
        try:
            return self.primary.hit(key, limit)
        except Exception as exc:  # noqa: BLE001 - Redis down must not take the API down
            now = time.monotonic()
            self._open_until = now + self.breaker_seconds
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


def trusted_header_ip(request: Request, header: str) -> str | None:
    """The client IP from a configured proxy header, else None.

    The RIGHTMOST entry of the (comma-separated, possibly repeated) header: a
    proxy that appends (nginx ``$proxy_add_x_forwarded_for``) puts the address it
    saw last; anything to the left was sent by the client and can be forged. A
    proxy that replaces the header leaves one entry, the same answer. Not an IP
    address (garbage, a port suffix, an empty header) -> None."""
    if not header:
        return None
    headers: Any = request.headers
    getlist = getattr(headers, "getlist", None)
    values = getlist(header) if callable(getlist) else [headers.get(header) or ""]
    entries = [e.strip() for v in values for e in str(v).split(",") if e.strip()]
    if not entries:
        return None
    candidate = entries[-1][:64]
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def client_ip(request: Request, header: str | None = None) -> str:
    """The caller's IP for per-IP buckets.

    The socket peer, unless a trusted proxy header is configured
    (``IDO_API_TRUSTED_IP_HEADER``, e.g. ``x-real-ip`` or ``x-forwarded-for``).
    Behind a reverse proxy the socket peer is the proxy, so without the setting
    every caller shares one bucket; WITH the setting but without a proxy in front
    that sets the header, callers could pick their own bucket, so it is off unless
    configured. List headers: the rightmost entry (``trusted_header_ip``).
    """
    name = get_settings().api_trusted_ip_header if header is None else header
    ip = trusted_header_ip(request, name) if name else None
    if ip:
        return ip
    return request.client.host if request.client else "unknown"

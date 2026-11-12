"""Sliding-window rate limiter for /api/v1 (API Security: "Rate limiting").

In-process on purpose: the student deployment runs one API container, and an
in-memory window adds no Redis round trip to every request. With several API
replicas each keeps its own window (the effective limit multiplies); the fix
then is a Redis-backed window behind this same interface.
"""

from __future__ import annotations

import threading
import time
from collections import defaultdict, deque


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


limiter = SlidingWindowLimiter()

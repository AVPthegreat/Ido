"""Rate limiter shared by API replicas (Redis) + trusted proxy IP (BREAK_REPORT open item)."""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest

from ido.api.v1.ratelimit import (
    ConfiguredLimiter,
    FallbackLimiter,
    RedisSlidingWindowLimiter,
    SlidingWindowLimiter,
    client_ip,
)


class FakeRedis:
    """The sorted-set subset the limiter uses (no server needed)."""

    def __init__(self) -> None:
        self.z: dict[str, dict[str, float]] = {}

    def pipeline(self, transaction: bool = True) -> FakePipe:
        return FakePipe(self)

    def zremrangebyscore(self, key, lo, hi):
        s = self.z.setdefault(key, {})
        for m in [m for m, sc in s.items() if lo <= sc <= hi]:
            del s[m]

    def zadd(self, key, mapping):
        self.z.setdefault(key, {}).update(mapping)

    def zcard(self, key):
        return len(self.z.get(key, {}))

    def zrange(self, key, a, b, withscores=False):
        items = sorted(self.z.get(key, {}).items(), key=lambda kv: kv[1])[a : b + 1]
        return [(m.encode(), sc) for m, sc in items]

    def pexpire(self, key, ms):
        return True

    def zrem(self, key, member):
        self.z.get(key, {}).pop(member, None)

    def scan_iter(self, match=""):
        return [k for k in list(self.z) if k.startswith(match.rstrip("*"))]

    def delete(self, key):
        self.z.pop(key, None)


class FakePipe:
    def __init__(self, r: FakeRedis) -> None:
        self.r, self.ops = r, []

    def __getattr__(self, name):
        def queue(*a, **k):
            self.ops.append((name, a, k))
            return self

        return queue

    def execute(self):
        return [getattr(self.r, n)(*a, **k) for n, a, k in self.ops]


class DownRedis:
    def pipeline(self, transaction: bool = True):
        raise ConnectionError("redis down")

    def scan_iter(self, match=""):
        raise ConnectionError("redis down")


class TestRedisWindow:
    def test_two_replicas_share_one_limit(self) -> None:
        shared = FakeRedis()
        a, b = RedisSlidingWindowLimiter(shared), RedisSlidingWindowLimiter(shared)
        allowed = sum(lim.hit("key:p", 10) is None for _ in range(10) for lim in (a, b))
        assert allowed == 10  # not 20: the limit no longer multiplies with replicas
        retry = a.hit("key:p", 10)
        assert retry is not None and 0 <= retry <= 60

    def test_a_refused_request_takes_no_slot(self) -> None:
        r = FakeRedis()
        lim = RedisSlidingWindowLimiter(r)
        for _ in range(3):
            lim.hit("k", 3)
        for _ in range(5):
            assert lim.hit("k", 3) is not None
        assert r.zcard("ido:rl:k") == 3

    def test_in_memory_replicas_do_multiply(self) -> None:
        a, b = SlidingWindowLimiter(), SlidingWindowLimiter()
        assert sum(lim.hit("k", 10) is None for _ in range(10) for lim in (a, b)) == 20


class TestFallback:
    def test_redis_down_falls_back_to_memory_and_logs(self, caplog) -> None:
        lim = FallbackLimiter(RedisSlidingWindowLimiter(DownRedis()), SlidingWindowLimiter())
        with caplog.at_level(logging.WARNING, logger="ido.api.ratelimit"):
            results = [lim.hit("k", 2) for _ in range(4)]
        assert results[:2] == [None, None] and all(r is not None for r in results[2:])
        warnings = [r for r in caplog.records if "Redis unavailable" in r.getMessage()]
        assert len(warnings) == 1  # logged, not once per request
        lim.reset()  # never raises

    def test_settings_pick_the_backend(self, monkeypatch) -> None:
        from ido.core.config import get_settings

        lim = ConfiguredLimiter()
        assert isinstance(lim._get(), SlidingWindowLimiter)  # default: memory
        monkeypatch.setenv("IDO_API_RATE_LIMIT_BACKEND", "redis")
        get_settings.cache_clear()
        lim.reset()
        assert isinstance(lim._get(), FallbackLimiter)
        # the test Redis URL points nowhere: requests are still limited, in memory
        assert lim.hit("k", 1) is None and lim.hit("k", 1) is not None


def _req(peer: str, headers: dict[str, str]):
    return SimpleNamespace(client=SimpleNamespace(host=peer), headers=headers)


class TestClientIp:
    def test_headers_are_ignored_unless_configured(self) -> None:
        req = _req("10.0.0.1", {"x-real-ip": "1.2.3.4", "x-forwarded-for": "5.6.7.8"})
        assert client_ip(req) == "10.0.0.1"  # type: ignore[arg-type]

    def test_the_configured_proxy_header_is_used(self, monkeypatch) -> None:
        from ido.core.config import get_settings

        monkeypatch.setenv("IDO_API_TRUSTED_IP_HEADER", "x-real-ip")
        get_settings.cache_clear()
        assert client_ip(_req("10.0.0.1", {"x-real-ip": "1.2.3.4, 9.9.9.9"})) == "1.2.3.4"  # type: ignore[arg-type]
        assert client_ip(_req("10.0.0.1", {})) == "10.0.0.1"  # type: ignore[arg-type]


@pytest.fixture
def api(monkeypatch, db_session):
    from fastapi.testclient import TestClient

    from ido.api.app import app
    from ido.api.v1.ratelimit import limiter

    limiter.reset()
    with TestClient(app) as c:
        yield c
    limiter.reset()


def test_behind_a_proxy_callers_get_their_own_auth_failure_bucket(api, monkeypatch) -> None:
    from ido.core.config import get_settings

    monkeypatch.setenv("IDO_API_TRUSTED_IP_HEADER", "x-real-ip")
    monkeypatch.setenv("IDO_API_AUTH_FAILURES_PER_MINUTE", "3")
    get_settings.cache_clear()

    def bad(ip: str) -> int:
        return api.get(
            "/api/v1/me", headers={"Authorization": "Bearer nope", "x-real-ip": ip}
        ).status_code

    assert [bad("1.1.1.1") for _ in range(4)] == [401, 401, 401, 429]
    assert bad("2.2.2.2") == 401  # another caller behind the same proxy is not locked out

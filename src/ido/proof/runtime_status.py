"""The proof worker's last docker runtime check, shared through Redis.

Only the proof worker has the docker CLI and socket, so only it can tell
whether IDO_PROOF_DOCKER_RUNTIME (runsc) is installed. It checks when it
starts, at every maintenance step and before each proof job, and stores the
result here: state (ok | missing | cannot-check), runtime and time.
`ido check-config` only reads that key (one Redis GET, 1 s timeouts): it never
runs docker. Docker's own error text is never stored; the worker logs it.
A result older than stale_after_s(), or dated more than FUTURE_SKEW_S in the
future (clock skew or a bad write), reads as unknown.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from dataclasses import dataclass

from ido.core.config import Settings
from ido.proof.sandbox import RUNTIME_CANNOT_CHECK, RUNTIME_MISSING, RUNTIME_OK

log = logging.getLogger("ido.proof.runtime_status")

STALE_AFTER_S = 600.0
FUTURE_SKEW_S = 60.0  # a checked_at further ahead than this is not trusted
_STATES = (RUNTIME_OK, RUNTIME_MISSING, RUNTIME_CANNOT_CHECK)


def status_key(settings: Settings) -> str:
    from ido.proof.jobs import proof_queue_name

    return f"ido:proof:runtime-check:{proof_queue_name(settings)}"


def stale_after_s(settings: Settings) -> float:
    """A worker refreshes the key every maintenance interval (IDO_PROOF_SWEEP_SECONDS,
    at least 60 s, as ido.queue.worker.sweep_interval): allow two."""
    return max(STALE_AFTER_S, 2.0 * max(60, int(settings.proof_sweep_seconds)))


_client: tuple[str, object] | None = None  # (redis_url, client), created on first use
_client_lock = threading.Lock()


def _redis(settings: Settings) -> object:
    """One process-wide client (1 s timeouts) for this key, created lazily and
    replaced only if IDO_REDIS_URL changes; its pool is reused across calls."""
    global _client
    with _client_lock:
        if _client is None or _client[0] != settings.redis_url:
            import redis as redis_lib

            _client = (
                settings.redis_url,
                redis_lib.Redis.from_url(
                    settings.redis_url, socket_connect_timeout=1, socket_timeout=1
                ),
            )
        return _client[1]


@dataclass(frozen=True)
class RuntimeStatus:
    state: str  # ok | missing | cannot-check
    runtime: str
    checked_at: float  # unix time

    def age_s(self, now: float | None = None) -> float:
        return max(0.0, (time.time() if now is None else now) - self.checked_at)


def publish_runtime_check(
    settings: Settings, *, connection: object | None = None, now: float | None = None
) -> str:
    """Run the docker runtime check here (the proof worker) and store its
    state. Returns the state, or '' when there is nothing to check (proof off,
    jail backend, default runtime). Never raises."""
    from ido.proof.stage import ProofConfig, docker_runtime_state

    if not settings.proof_enabled:
        return ""
    pc = ProofConfig.from_settings(settings)
    if pc.sandbox != "docker" or not pc.docker_runtime:
        return ""
    try:
        state, _problem = docker_runtime_state(pc)  # the problem text is logged there
        record = {
            "state": state,
            "runtime": pc.docker_runtime,
            "checked_at": time.time() if now is None else now,
        }
        conn = connection if connection is not None else _redis(settings)
        ttl = int(stale_after_s(settings) * 2)
        conn.set(status_key(settings), json.dumps(record), ex=ttl)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - reporting never stops the worker
        log.warning("could not store the docker runtime check", exc_info=True)
        return ""
    return state


def read_runtime_status(
    settings: Settings, *, connection: object | None = None, now: float | None = None
) -> RuntimeStatus | None:
    """The worker's last check of the configured runtime, or None when there
    is none, it is stale, dated in the future or for another runtime. Raises on Redis errors."""
    conn = connection if connection is not None else _redis(settings)
    raw = conn.get(status_key(settings))  # type: ignore[attr-defined]
    if not raw:
        return None
    try:
        data = json.loads(raw)
        status = RuntimeStatus(
            state=str(data["state"]),
            runtime=str(data["runtime"]),
            checked_at=float(data["checked_at"]),
        )
    except (ValueError, KeyError, TypeError):
        return None
    if status.state not in _STATES:
        return None
    if status.runtime != settings.proof_docker_runtime.strip():
        return None
    current = time.time() if now is None else now
    if status.checked_at > current + FUTURE_SKEW_S:
        return None  # from the future: would read as "0 min ago" forever
    if status.age_s(current) > stale_after_s(settings):
        return None
    return status

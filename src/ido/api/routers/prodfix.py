"""POST /api/webhooks/errors/{key_id} — production error intake (docs/prodfix.md).

Each repository has its own signing key (ido.prodfix.keys); the key id is in
the URL and the repository comes from the key, never from the body.

Order is load-bearing, cheapest and safest checks first:
  1. feature flag + master secrets key configured (else 404: no endpoint)
  2. optional pre-auth per-IP limit, ONLY when a trusted proxy header names
     the real client (IDO_PRODFIX_TRUSTED_IP_HEADER); the socket peer behind
     a proxy is the proxy, and limiting it would let anyone lock out everyone
  3. size limit on the declared AND the actual body (413)
  4. key lookup, timestamp window, HMAC over the raw bytes, all before any
     parsing (401)
  5. per-key and per-installation limits, counted only for signed requests
     (429), so unsigned noise cannot use up a sender's budget
  6. replay cache, shared by every worker (Redis, TTL 10 min, never less
     than the signature window): one
     signature and one delivery id are each accepted once (409); Redis
     unreachable = 503, never accepted unchecked
  7. parse + validate; a body naming another repository is refused (400)
  8. dedupe by fingerprint; per-repo daily cap; enqueue the fix job (202)
"""

from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from ido.api.deps import get_session
from ido.api.v1.ratelimit import SlidingWindowLimiter
from ido.core.config import get_settings
from ido.prodfix.events import EventError, parse_event
from ido.prodfix.intake import record_error
from ido.prodfix.keys import (
    RedisReplayCache,
    ReplayStore,
    ReplayUnavailable,
    cipher,
    claim_delivery,
    replay_keys,
    resolve_key,
    touch,
    verify_signature,
)

logger = logging.getLogger("ido.api.prodfix")

router = APIRouter()
limiter = SlidingWindowLimiter()
_replays: ReplayStore | None = None


def replay_store() -> ReplayStore:
    """The shared (Redis) replay cache, built on first use."""
    global _replays
    if _replays is None:
        import redis as redis_lib

        settings = get_settings()
        client = redis_lib.Redis.from_url(
            settings.redis_url, socket_timeout=2, socket_connect_timeout=2
        )
        _replays = RedisReplayCache(client, ttl=settings.prodfix_replay_ttl_effective())
    return _replays


def set_replay_store(store: ReplayStore | None) -> None:
    """Replace the replay cache (tests: an in-process ReplayCache)."""
    global _replays
    _replays = store


def _trusted_client_ip(request: Request, header: str) -> str | None:
    """The real client address from the configured proxy header, else None
    (rightmost list entry, validated: ido.api.v1.ratelimit.trusted_header_ip)."""
    from ido.api.v1.ratelimit import trusted_header_ip

    return trusted_header_ip(request, header)


def _limited(key: str, limit: int) -> JSONResponse | None:
    retry = limiter.hit(key, max(1, limit))
    if retry is None:
        return None
    return JSONResponse(
        status_code=429,
        content={"error": "rate limited"},
        headers={"Retry-After": str(int(retry) + 1)},
    )


@router.post("/api/webhooks/errors/{key_id}", response_model=None)
async def production_error_webhook(
    key_id: str, request: Request, session: Session = Depends(get_session)
) -> JSONResponse:
    try:
        return await _handle(key_id, request, session)
    finally:
        session.close()


async def _handle(key_id: str, request: Request, session: Session) -> JSONResponse:
    settings = get_settings()
    if not settings.prodfix_enabled or cipher(settings.prodfix_secrets_key) is None:
        return JSONResponse(status_code=404, content={"error": "not found"})

    ip = _trusted_client_ip(request, settings.prodfix_trusted_ip_header)
    if ip is not None:
        limited = _limited(f"ip:{ip}", settings.prodfix_ip_rate_limit_per_minute)
        if limited is not None:
            return limited

    cap = settings.prodfix_max_body_bytes
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > cap):
        return JSONResponse(status_code=413, content={"error": f"body over {cap} bytes"})
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > cap:  # chunked bodies have no content-length
            return JSONResponse(status_code=413, content={"error": f"body over {cap} bytes"})

    key = resolve_key(session, key_id, master_key=settings.prodfix_secrets_key)
    # unknown, expired and badly signed all look the same to the sender
    if key is None:
        return JSONResponse(status_code=401, content={"error": "bad signature"})
    headers = {k.lower(): v for k, v in request.headers.items()}
    check = verify_signature(
        key.secret,
        raw,
        headers,
        scheme=key.scheme,  # the key's one scheme; the other is never tried
        max_age=settings.prodfix_signature_max_age_seconds,
    )
    if not check.ok:
        return JSONResponse(status_code=401, content={"error": "bad signature"})
    for bucket, limit in (
        (f"key:{key.key_id}", settings.prodfix_rate_limit_per_minute),
        (f"inst:{key.installation_id}", settings.prodfix_rate_limit_per_installation_minute),
    ):
        limited = _limited(bucket, limit)
        if limited is not None:
            return limited

    claims = replay_keys(key.key_id, check, headers)
    try:
        store = replay_store()
        if not claim_delivery(store, claims):
            return JSONResponse(status_code=409, content={"error": "replayed delivery"})
    except ReplayUnavailable:
        logger.warning("prodfix replay cache unavailable; delivery refused")
        return JSONResponse(status_code=503, content={"error": "try again later"})

    try:
        err = parse_event(json.loads(raw), repository=key.repository)
        # the per-repo key verified this delivery (the only path that sets
        # these); the scheme decides whether auto-merge is possible at all
        err.authenticated = True
        err.scheme = check.scheme
        err.key_id = key.key_id
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "invalid json"})
    except EventError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})

    touch(session, key.key_id)
    result = record_error(session, err, max_per_repo_day=settings.prodfix_max_fixes_per_repo_day)
    incident = result.incident
    body = {"status": result.status, "incident": incident.external_key}
    if result.status != "accepted":
        return JSONResponse(status_code=200, content=body)

    from ido.queue.enqueue import enqueue_prodfix

    try:
        enqueue_prodfix(str(incident.id))
    except Exception:
        # nothing will work on it: drop the row so a retry of the webhook is
        # not swallowed as a duplicate of a job that never ran
        logger.exception("prodfix enqueue failed for %s", incident.external_key)
        session.delete(incident)
        session.commit()
        for claim in claims:  # the sender's retry of this delivery must get through
            store.forget(claim)
        return JSONResponse(status_code=503, content={"error": "queue unavailable, retry"})
    return JSONResponse(status_code=202, content=body)

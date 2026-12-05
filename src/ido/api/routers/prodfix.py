"""POST /api/webhooks/errors — production error intake (docs/prodfix.md).

Order is load-bearing, cheapest and safest checks first:
  1. feature flag + secret configured (else 404: the endpoint does not exist)
  2. per-IP rate limit (429)
  3. size limit on the declared AND the actual body (413)
  4. HMAC signature over the raw bytes, before any parsing (401)
  5. parse + validate (400)
  6. dedupe by fingerprint; per-repo daily cap; enqueue the fix job (202)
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
from ido.prodfix.intake import record_error, verify

logger = logging.getLogger("ido.api.prodfix")

router = APIRouter()
limiter = SlidingWindowLimiter()


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@router.post("/api/webhooks/errors", response_model=None)
async def production_error_webhook(
    request: Request, session: Session = Depends(get_session)
) -> JSONResponse:
    settings = get_settings()
    if not settings.prodfix_enabled or not settings.prodfix_webhook_secret:
        session.close()
        return JSONResponse(status_code=404, content={"error": "not found"})

    retry = limiter.hit(f"ip:{_client_ip(request)}", settings.prodfix_rate_limit_per_minute)
    if retry is not None:
        session.close()
        return JSONResponse(
            status_code=429,
            content={"error": "rate limited"},
            headers={"Retry-After": str(int(retry) + 1)},
        )

    cap = settings.prodfix_max_body_bytes
    declared = request.headers.get("content-length")
    if declared is not None and (not declared.isdigit() or int(declared) > cap):
        session.close()
        return JSONResponse(status_code=413, content={"error": f"body over {cap} bytes"})
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > cap:  # chunked bodies have no content-length
            session.close()
            return JSONResponse(status_code=413, content={"error": f"body over {cap} bytes"})

    if not verify(
        settings.prodfix_webhook_secret,
        raw,
        request.headers.get("x-ido-signature"),
        request.headers.get("sentry-hook-signature"),
    ):
        session.close()
        return JSONResponse(status_code=401, content={"error": "bad signature"})

    try:
        err = parse_event(json.loads(raw), repo_hint=request.query_params.get("repo", ""))
    except (json.JSONDecodeError, UnicodeDecodeError):
        session.close()
        return JSONResponse(status_code=400, content={"error": "invalid json"})
    except EventError as exc:
        session.close()
        return JSONResponse(status_code=400, content={"error": str(exc)})

    result = record_error(session, err, max_per_repo_day=settings.prodfix_max_fixes_per_repo_day)
    incident = result.incident
    body = {"status": result.status, "incident": incident.external_key}
    if result.status != "accepted":
        return JSONResponse(status_code=200, content=body)

    from ido.queue.enqueue import enqueue_prodfix

    try:
        enqueue_prodfix(str(incident.id))
    except Exception:
        # nothing will work on it: mark it so a retry of the webhook is not
        # swallowed as a duplicate of a job that never ran
        logger.exception("prodfix enqueue failed for %s", incident.external_key)
        session.delete(incident)
        session.commit()
        return JSONResponse(status_code=503, content={"error": "queue unavailable, retry"})
    return JSONResponse(status_code=202, content=body)

"""POST /api/webhooks/github — the front door of the slice (plan Section 3).

Order matters and is load-bearing:
  1. verify HMAC against the RAW body (before any parsing)
  2. dedupe by X-GitHub-Delivery GUID
  3. upsert rows + create job + enqueue (one transaction; enqueue inside it)
  4. return 202 fast — review happens in the worker
"""

from __future__ import annotations

import hashlib
import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ido.api.deps import get_session
from ido.core.config import get_settings
from ido.github.webhook import verify_signature
from ido.review.ingest import ingest_webhook, record_delivery

logger = logging.getLogger("ido.api.webhooks")

router = APIRouter()


@router.post("/api/webhooks/github", response_model=None)
async def github_webhook(
    request: Request, session: Session = Depends(get_session)
) -> JSONResponse | dict[str, str]:
    raw = await request.body()
    settings = get_settings()

    if not settings.github_webhook_secret:
        # Fail closed: an unverified webhook is worse than a rejected one.
        return JSONResponse(status_code=503, content={"error": "webhook secret not configured"})

    signature = request.headers.get("x-hub-signature-256")
    if not verify_signature(settings.github_webhook_secret, raw, signature):
        raise HTTPException(status_code=401, detail="bad signature")

    event = request.headers.get("x-github-event", "")
    delivery = request.headers.get("x-github-delivery", "")
    if not delivery:
        return JSONResponse(status_code=400, content={"error": "missing delivery id"})

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return JSONResponse(status_code=400, content={"error": "invalid json"})

    if event == "ping":
        session.close()
        return {"status": "pong"}
    if event != "pull_request":
        session.commit()
        return {"status": "ignored", "event": event}

    if not record_delivery(
        session,
        delivery_guid=delivery,
        event=event,
        action=payload.get("action"),
        payload_sha256=hashlib.sha256(raw).hexdigest(),
    ):
        return {"status": "duplicate"}

    try:
        job = ingest_webhook(session, payload=payload, delivery_guid=delivery)
    except IntegrityError:
        # Concurrent duplicate delivery lost the insert race — same outcome.
        session.rollback()
        return {"status": "duplicate"}
    except Exception:
        # Redis down or similar: transaction rolled back inside ingest; let
        # GitHub redeliver rather than acknowledging a lost job.
        logger.exception("webhook ingestion failed")
        session.rollback()
        raise HTTPException(status_code=500, detail="ingestion failed") from None

    if job is None:
        session.commit()  # remember the delivery so ignored actions stay ignored
        return {"status": "ignored", "reason": "action or draft PR"}

    return JSONResponse(status_code=202, content={"status": "enqueued", "job_id": str(job.id)})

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
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ido.api.deps import get_session
from ido.api.security import read_capped_body
from ido.core.config import get_settings
from ido.db.models import PullRequest, Repository
from ido.github.webhook import verify_signature
from ido.github.webhook_payloads import pull_request_shape_error
from ido.installations.service import handle_installation_event, touch_installation
from ido.review.ingest import ingest_webhook, record_delivery

logger = logging.getLogger("ido.api.webhooks")

router = APIRouter()

HANDLED_EVENTS = {
    "pull_request",
    "issue_comment",
    "installation",
    "installation_repositories",
}


@router.post("/api/webhooks/github", response_model=None)
async def github_webhook(
    request: Request, session: Session = Depends(get_session)
) -> JSONResponse | dict[str, str]:
    settings = get_settings()

    if not settings.github_webhook_secret:
        # Fail closed: an unverified webhook is worse than a rejected one.
        return JSONResponse(status_code=503, content={"error": "webhook secret not configured"})

    raw = await read_capped_body(request, settings.webhook_max_body_bytes)
    if raw is None:
        return JSONResponse(status_code=413, content={"error": "payload too large"})

    signature = request.headers.get("x-hub-signature-256")
    if not verify_signature(settings.github_webhook_secret, raw, signature):
        raise HTTPException(status_code=401, detail="bad signature")

    event = request.headers.get("x-github-event", "")
    delivery = request.headers.get("x-github-delivery", "")
    if not delivery:
        return JSONResponse(status_code=400, content={"error": "missing delivery id"})

    try:
        payload = json.loads(raw)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"error": "invalid json"})
    if not isinstance(payload, dict):
        # signed but not an event object (a JSON list, string, number): not GitHub
        return JSONResponse(status_code=400, content={"error": "payload is not an object"})

    if event == "ping":
        session.close()
        return {"status": "pong"}
    if event not in HANDLED_EVENTS:
        session.commit()
        return {"status": "ignored", "event": event}

    if event == "pull_request":
        # shape first, BEFORE ingest: a wrong shape can never succeed on a retry
        # (400); an error inside ingest is a real bug or outage (500, logged)
        shape_error = pull_request_shape_error(payload)
        if shape_error is not None:
            logger.warning("%s (delivery %s)", shape_error, delivery)
            session.rollback()
            return JSONResponse(status_code=400, content={"error": "malformed payload"})

    if not record_delivery(
        session,
        delivery_guid=delivery,
        event=event,
        action=payload.get("action"),
        payload_sha256=hashlib.sha256(raw).hexdigest(),
    ):
        return {"status": "duplicate"}

    # US-001 "webhook is confirmed active": stamp the installation's last event.
    touch_installation(session, payload, event)

    if event in ("installation", "installation_repositories"):
        outcome = handle_installation_event(session, event, payload)
        session.commit()
        return outcome

    if event == "issue_comment":
        return _handle_issue_comment(session, payload)

    if event == "pull_request" and payload.get("action") in ("closed", "reopened"):
        _track_pr_state(session, payload)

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

    # ingest may have created the installation just now: stamp it too.
    touch_installation(session, payload, event)
    session.commit()  # also remembers the delivery so ignored actions stay ignored

    if job is None:
        return {"status": "ignored", "reason": "action or draft PR"}

    return JSONResponse(status_code=202, content={"status": "enqueued", "job_id": str(job.id)})


def _track_pr_state(session: Session, payload: dict) -> None:
    """Acceptance tracking (ido.outcomes): closed -> open findings `ignored`,
    reopened -> back to `open`. In a savepoint: a failure here never loses the
    delivery or a review job."""
    from ido.outcomes import on_pull_request_state

    for attempt in (1, 2):  # a review job may insert the same outcome rows at once
        try:
            with session.begin_nested():
                on_pull_request_state(session, payload)
            return
        except IntegrityError:
            if attempt == 2:
                logger.exception("outcome tracking failed for a pull_request event")
        except Exception:
            logger.exception("outcome tracking failed for a pull_request event")
            return


def _handle_issue_comment(session: Session, payload: dict) -> JSONResponse | dict[str, str]:
    """/ido commands on PR comments (plan Section 12, step 1–2 + 5)."""
    from ido.fixes.commands import parse_command
    from ido.fixes.service import handle_fix_command
    from ido.resolution.commands import handle_resolution_command, parse_resolution_command
    from ido.review.jobs import build_github_client

    if payload.get("action") != "created":
        session.commit()
        return {"status": "ignored", "reason": "action"}
    issue = payload.get("issue") or {}
    if not issue.get("pull_request"):
        session.commit()
        return {"status": "ignored", "reason": "not a PR comment"}

    comment = payload.get("comment") or {}
    body = comment.get("body") or ""
    resolution_command = parse_resolution_command(body)
    command = None if resolution_command is not None else parse_command(body)
    if command is None and resolution_command is None:
        session.commit()
        return {"status": "ignored", "reason": "not an /ido command"}
    if (comment.get("user") or {}).get("type") == "Bot":
        # never act on a bot's comment: Ido's own replies quote finding and fix
        # keys, and a CI bot may echo attacker text such as "/ido approve FX-…"
        session.commit()
        return {"status": "ignored", "reason": "bot comment"}

    full_name = (payload.get("repository") or {}).get("full_name")
    repo = (
        session.scalar(select(Repository).where(Repository.full_name == full_name))
        if isinstance(full_name, str)
        else None
    )
    pr = (
        session.scalar(
            select(PullRequest).where(
                PullRequest.repository_id == repo.id,
                PullRequest.number == issue.get("number"),
            )
        )
        if repo is not None
        else None
    )
    if repo is None or pr is None:
        session.commit()
        return {"status": "ignored", "reason": "unknown repo/PR (deliver a PR webhook first)"}

    commenter = (payload.get("comment") or {}).get("user", {}).get("login", "unknown")
    github = build_github_client(session, repo)
    if resolution_command is not None:
        try:
            outcome = handle_resolution_command(
                session,
                github,
                command=resolution_command,
                repository=repo,
                pr=pr,
                commenter=commenter,
            )
        except Exception:
            logger.exception("resolution command failed")
            session.rollback()
            raise HTTPException(status_code=500, detail="command failed") from None
        status = outcome.get("status", "ok")
        if status in ("refused", "ignored"):
            return {"status": status, "reason": outcome.get("reason", "")}
        return JSONResponse(status_code=202, content=outcome)
    assert command is not None
    outcome = handle_fix_command(
        session,
        github,
        command=command,
        repository=repo,
        pr=pr,
        commenter=commenter,
        commenter_id=_account_id(payload),
    )
    status = outcome.get("status", "ok")
    if status in ("refused", "ignored"):
        return {"status": status, "reason": outcome.get("reason", "")}
    return JSONResponse(status_code=202, content=outcome)


def _account_id(payload: dict) -> int | None:
    """The commenter's GitHub numeric account id (stable across renames)."""
    uid = ((payload.get("comment") or {}).get("user") or {}).get("id")
    return uid if isinstance(uid, int) and not isinstance(uid, bool) and uid > 0 else None

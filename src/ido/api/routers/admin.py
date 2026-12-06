"""Admin endpoints (bearer token): manual review trigger + job/review/audit reads.

Ops/debug/demo surface only — no product dashboard (plan Section 5).
"""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.api.deps import get_session, require_admin
from ido.audit.service import audit
from ido.core.config import get_settings
from ido.db.models import AuditEvent, Finding, PullRequest, Repository, Review, ReviewJob
from ido.queue.enqueue import enqueue_review_job
from ido.review.ingest import create_review_job

router = APIRouter(dependencies=[Depends(require_admin)])


class ManualReviewRequest(BaseModel):
    repo: str = Field(min_length=3, max_length=200)  # owner/name
    pr_number: int = Field(ge=1)
    commit_sha: str | None = None  # optional; worker fetches the real head anyway


@router.post("/api/admin/reviews", status_code=202)
def trigger_review(body: ManualReviewRequest, session: Session = Depends(get_session)) -> dict:
    if get_settings().paused:
        raise HTTPException(status_code=503, detail="ido is globally paused (IDO_PAUSED)")
    repo = session.scalar(select(Repository).where(Repository.full_name == body.repo))
    if repo is None:
        raise HTTPException(
            status_code=404,
            detail=f"unknown repo {body.repo!r} — it must be known from a webhook first",
        )
    if not repo.is_active:
        raise HTTPException(status_code=409, detail=f"repo {body.repo!r} is deactivated")
    pr = session.scalar(
        select(PullRequest).where(
            PullRequest.repository_id == repo.id, PullRequest.number == body.pr_number
        )
    )
    if pr is None:
        pr = PullRequest(
            repository_id=repo.id, number=body.pr_number, head_sha=body.commit_sha or ""
        )
        session.add(pr)
        session.flush()
    elif body.commit_sha:
        pr.head_sha = body.commit_sha

    job = create_review_job(session, pr, trigger="manual")
    try:
        enqueue_review_job(str(job.id))
    except Exception:
        session.rollback()
        raise HTTPException(status_code=503, detail="queue unavailable") from None
    session.commit()
    return {"status": "enqueued", "job_id": str(job.id)}


@router.get("/api/admin/jobs/{job_id}")
def get_job(job_id: str, session: Session = Depends(get_session)) -> dict:
    try:
        parsed = uuid.UUID(job_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="bad job id") from None
    job = session.get(ReviewJob, parsed)
    if job is None:
        raise HTTPException(status_code=404, detail="job not found")
    return {
        "id": str(job.id),
        "pull_request_id": job.pull_request_id,
        "trigger": job.trigger,
        "status": job.status,
        "attempt": job.attempt,
        "error": job.error,
        "worker_id": job.worker_id,
        "commit_sha": job.commit_sha,
        "enqueued_at": job.enqueued_at.isoformat() if job.enqueued_at else None,
        "started_at": job.started_at.isoformat() if job.started_at else None,
        "finished_at": job.finished_at.isoformat() if job.finished_at else None,
        "usage": job.usage,
    }


@router.get("/api/admin/reviews/{review_id}")
def get_review(review_id: int, session: Session = Depends(get_session)) -> dict:
    review = session.get(Review, review_id)
    if review is None:
        raise HTTPException(status_code=404, detail="review not found")
    findings = session.scalars(
        select(Finding).where(Finding.review_id == review.id).order_by(Finding.id)
    ).all()
    return {
        "id": review.id,
        "review_job_id": str(review.review_job_id),
        "pull_request_id": review.pull_request_id,
        "commit_sha": review.commit_sha,
        "summary": review.summary,
        "models": review.models,
        "comment_id": review.comment_id,
        "status": review.status,
        "created_at": review.created_at.isoformat() if review.created_at else None,
        "findings": [
            {
                "id": f.id,
                "external_key": f.external_key,
                "category": f.category,
                "severity": f.severity,
                "file_path": f.file_path,
                "line_start": f.line_start,
                "line_end": f.line_end,
                "title": f.title,
                "gate_status": f.gate_status,
                "gate_reason": f.gate_reason,
                "confidence": float(f.confidence) if f.confidence is not None else None,
                "comment_id": f.comment_id,
            }
            for f in findings
        ],
    }


@router.get("/api/admin/audit")
def query_audit(
    session: Session = Depends(get_session),
    action: str | None = Query(default=None),
    entity_type: str | None = Query(default=None),
    entity_id: str | None = Query(default=None),
    actor: str | None = Query(default=None),
    job_id: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=1000),
) -> dict:
    q = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)
    if action:
        q = q.where(AuditEvent.action == action)
    if entity_type:
        q = q.where(AuditEvent.entity_type == entity_type)
    if entity_id:
        q = q.where(AuditEvent.entity_id == entity_id)
    if actor:
        q = q.where(AuditEvent.actor == actor)
    if job_id:
        try:
            q = q.where(AuditEvent.job_id == uuid.UUID(job_id))
        except ValueError:
            raise HTTPException(status_code=400, detail="bad job_id") from None
    events = list(session.scalars(q))
    return {
        "events": [
            {
                "id": e.id,
                "occurred_at": e.occurred_at.isoformat() if e.occurred_at else None,
                "actor": e.actor,
                "action": e.action,
                "entity_type": e.entity_type,
                "entity_id": e.entity_id,
                "job_id": str(e.job_id) if e.job_id else None,
                "payload": e.payload,
            }
            for e in events
        ]
    }


@router.get("/api/admin/fixes/{fix_id}")
def get_fix(fix_id: str, session: Session = Depends(get_session)) -> dict:
    from ido.db.models import FixRequest

    try:
        parsed = int(fix_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="bad fix id") from None
    fix = session.get(FixRequest, parsed)
    if fix is None:
        raise HTTPException(status_code=404, detail="fix not found")
    return {
        "id": str(fix.id),
        "external_key": fix.external_key,
        "finding_id": fix.finding_id,
        "requested_by": fix.requested_by_login,
        "status": fix.status,
        "base_sha": fix.base_sha,
        "branch": fix.branch,
        "fix_pr_number": fix.fix_pr_number,
        "expires_at": fix.expires_at.isoformat() if fix.expires_at else None,
        "error": fix.error,
        "validation": fix.validation,
        "preview_diff": fix.preview_diff,
    }


@router.post("/api/admin/fixes/{fix_id}/regenerate-preview", status_code=202)
def regenerate_preview(fix_id: str, session: Session = Depends(get_session)) -> dict:
    """Debug/ops: reset a failed/expired/stale fix back to preview_pending."""
    from ido.db.models import FixRequest, FixStatus
    from ido.queue.enqueue import enqueue_fix_request

    try:
        parsed = int(fix_id)
    except ValueError:
        raise HTTPException(status_code=400, detail="bad fix id") from None
    fix = session.get(FixRequest, parsed)
    if fix is None:
        raise HTTPException(status_code=404, detail="fix not found")
    if fix.status == FixStatus.applied.value:
        raise HTTPException(status_code=409, detail="fix already applied")
    fix.status = FixStatus.preview_pending.value
    fix.error = None
    fix.expires_at = None
    audit(
        session,
        actor="api",
        action="fix_preview_regenerated",
        entity_type="fix_request",
        entity_id=fix.id,
        payload={},
    )
    session.commit()
    try:
        enqueue_fix_request(str(fix.id))
    except Exception:
        session.rollback()
        raise HTTPException(status_code=503, detail="queue unavailable") from None
    session.commit()
    return {"status": "enqueued", "fix_id": str(fix.id), "fix_key": fix.external_key}


# --- production fixes: kill switch + webhook key rotation (docs/prodfix.md) ---------


class KillSwitchRequest(BaseModel):
    engaged: bool
    repository: str | None = Field(default=None, max_length=200)  # None = global
    reason: str = Field(default="", max_length=300)


@router.get("/api/admin/prodfix/kill-switch")
def prodfix_kill_switch_status(session: Session = Depends(get_session)) -> dict:
    from ido.prodfix.killswitch import list_switches

    return {
        "env_hard_off": get_settings().prodfix_kill_switch,
        "switches": [
            {"scope": r.scope, "engaged": r.engaged, "reason": r.reason, "by": r.updated_by}
            for r in list_switches(session)
        ],
    }


@router.post("/api/admin/prodfix/kill-switch")
def prodfix_kill_switch_set(
    body: KillSwitchRequest, session: Session = Depends(get_session)
) -> dict:
    from ido.prodfix.killswitch import set_kill_switch

    row = set_kill_switch(
        session,
        engaged=body.engaged,
        actor="admin-token",
        repository=body.repository,
        reason=body.reason,
    )
    session.commit()
    return {"scope": row.scope, "engaged": row.engaged}


class RotateKeyRequest(BaseModel):
    repository: str = Field(min_length=3, max_length=200)
    grace_minutes: int = Field(default=0, ge=0, le=1440)
    # generates the secret, so only "ido" (a Sentry key imports Sentry's
    # client secret: use the CLI). None = the scheme of the active key.
    scheme: Literal["ido"] | None = None


@router.post("/api/admin/prodfix/keys/rotate")
def prodfix_rotate_key(body: RotateKeyRequest, session: Session = Depends(get_session)) -> dict:
    """New signing key for the repository (the secret is in this answer only)."""
    from ido.prodfix.keys import WebhookKeyError, rotate_key

    try:
        row, secret = rotate_key(
            session,
            body.repository,
            master_key=get_settings().prodfix_secrets_key,
            actor="admin-token",
            grace_minutes=body.grace_minutes,
            scheme=body.scheme,
        )
    except WebhookKeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    session.commit()
    return {
        "key_id": row.key_id,
        "repository": row.repository_full_name,
        "scheme": row.scheme,
        "url_path": f"/api/webhooks/errors/{row.key_id}",
        "secret": secret,
    }

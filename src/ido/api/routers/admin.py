"""Admin endpoints (bearer token): manual review trigger + job/review reads.

Ops/debug/demo surface only — no product dashboard (plan Section 5).
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.api.deps import get_session, require_admin
from ido.db.models import Finding, PullRequest, Repository, Review, ReviewJob
from ido.queue.enqueue import enqueue_review_job
from ido.review.ingest import create_review_job

router = APIRouter(dependencies=[Depends(require_admin)])


class ManualReviewRequest(BaseModel):
    repo: str = Field(min_length=3, max_length=200)  # owner/name
    pr_number: int = Field(ge=1)
    commit_sha: str | None = None  # optional; worker fetches the real head anyway


@router.post("/api/admin/reviews", status_code=202)
def trigger_review(body: ManualReviewRequest, session: Session = Depends(get_session)) -> dict:
    repo = session.scalar(select(Repository).where(Repository.full_name == body.repo))
    if repo is None:
        raise HTTPException(
            status_code=404,
            detail=f"unknown repo {body.repo!r} — it must be known from a webhook first",
        )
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

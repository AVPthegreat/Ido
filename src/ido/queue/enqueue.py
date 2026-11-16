"""Enqueue helpers — the only place RQ's enqueue API is touched.

Jobs carry the job UUID string and nothing else (plan Section 7). Retries:
max 3 attempts with growing intervals + per-job timeout 600 s. `on_failure`
fires only after the final attempt (RQ moves the job to the failed registry),
which is where the polite PR note is triggered.
"""

from __future__ import annotations

import redis as redis_lib
from rq import Queue, Retry


def review_rq_job_id(job_id: str) -> str:
    """The RQ job id of a review job (lets the worker check it is really queued)."""
    return f"review-{job_id}"


def enqueue_review_job(job_id: str) -> str:
    """Enqueue one review job; returns the RQ job id."""
    from ido.core.config import get_settings

    settings = get_settings()
    connection = redis_lib.Redis.from_url(settings.redis_url)
    queue_name = settings.worker_queues.split(",")[0].strip() or "review"
    queue = Queue(queue_name, connection=connection)
    rq_job = queue.enqueue(
        "ido.review.jobs.run_review_job",
        job_id,
        retry=Retry(max=3, interval=[15, 60, 180]),
        on_failure="ido.review.jobs.on_review_job_death",
        job_timeout=settings.job_timeout_seconds,
        job_id=review_rq_job_id(job_id),
    )
    return rq_job.id


def enqueue_fix_request(fix_id: str) -> str:
    """Enqueue one fix-request preview job on the fix queue."""
    from ido.core.config import get_settings

    settings = get_settings()
    connection = redis_lib.Redis.from_url(settings.redis_url)
    queues = [q.strip() for q in settings.worker_queues.split(",") if q.strip()]
    queue_name = "fix" if "fix" in queues else queues[0]
    queue = Queue(queue_name, connection=connection)
    rq_job = queue.enqueue(
        "ido.fixes.worker.run_fix_request",
        fix_id,
        retry=Retry(max=2, interval=[30, 120]),
        job_timeout=300,
    )
    return rq_job.id

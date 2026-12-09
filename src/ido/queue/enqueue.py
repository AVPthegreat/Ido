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
        on_stopped="ido.review.jobs.on_review_job_stopped",  # a stop is never retried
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


def _prodfix_queue() -> Queue:
    from ido.core.config import get_settings

    settings = get_settings()
    connection = redis_lib.Redis.from_url(settings.redis_url)
    queues = [q.strip() for q in settings.worker_queues.split(",") if q.strip()]
    return Queue("fix" if "fix" in queues else queues[0], connection=connection)


def enqueue_prodfix(incident_id: str) -> str:
    """Diagnose + fix + prove one production incident (src/ido/prodfix/worker.py)."""
    from ido.prodfix.config import PRODFIX_JOB_TIMEOUT_SECONDS

    rq_job = _prodfix_queue().enqueue(
        "ido.prodfix.worker.run_prodfix",
        incident_id,
        retry=Retry(max=1, interval=[60]),
        job_timeout=PRODFIX_JOB_TIMEOUT_SECONDS,
        job_id=f"prodfix-{incident_id}",
    )
    return rq_job.id


def enqueue_prodfix_merge_check(incident_id: str, delay_seconds: int) -> str:
    """Re-check CI on a fix PR later (needs the worker's scheduler, which it runs)."""
    from datetime import timedelta

    rq_job = _prodfix_queue().enqueue_in(
        timedelta(seconds=max(1, delay_seconds)),
        "ido.prodfix.worker.run_prodfix_merge_check",
        incident_id,
        job_timeout=120,
    )
    return rq_job.id

"""RQ job entrypoints — the worker side of the slice.

Contract (plan Section 7): the queue carries ONLY the job UUID. Postgres is
the source of truth; a retried job re-reads its state and stays correct.
Retries are configured at enqueue time (see queue/enqueue.py); this module
owns the job lifecycle marks and the permanent-failure path.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import get_settings
from ido.core.errors import ConfigurationError
from ido.db.models import (
    Installation,
    JobStatus,
    PullRequest,
    Repository,
    ReviewJob,
    utcnow,
)
from ido.db.session import get_session_factory
from ido.github.client import GitHubClient
from ido.llm.budget import BudgetGuard, budget_router
from ido.llm.client import NoLLM
from ido.llm.router import ModelRouter, build_router
from ido.repo_config import load_repo_config_github
from ido.review.pipeline import run_pipeline

logger = logging.getLogger("ido.jobs")

ACTOR = "ido-worker"


def build_github_client(session: Session, repository: Repository) -> GitHubClient:
    settings = get_settings()
    if settings.github_token:
        return GitHubClient(pat_token=settings.github_token)
    return GitHubClient(installation_id=_installation_github_id(session, repository))


def run_review_job(job_id: str) -> None:
    session = get_session_factory()()
    guard: BudgetGuard | None = None
    try:
        job = session.get(ReviewJob, uuid.UUID(job_id))
        if job is None:
            raise RuntimeError(f"review job {job_id} not found")
        if job.status == JobStatus.succeeded.value:
            logger.info("job %s already succeeded — idempotent skip", job_id)
            return

        # Start and the "do I defer?" decision are ONE step per PR, under a lock
        # (review of PR #47): two same-head jobs starting at once could each defer
        # to the other and leave the head unreviewed. First to start wins.
        from ido.review.incremental import review_start_lock, superseded_by

        paused = get_settings().paused
        with review_start_lock(session, job.pull_request_id):
            job.status = JobStatus.running.value
            job.attempt += 1
            job.started_at = utcnow()
            try:
                from rq import get_current_job

                rq_current = get_current_job()
                job.worker_id = rq_current.id if rq_current else "inline"
            except Exception:  # noqa: BLE001 - not running under RQ (direct call/tests)
                job.worker_id = "inline"
            audit(
                session,
                actor=ACTOR,
                action="job_started",
                entity_type="review_job",
                entity_id=job.id,
                job_id=job.id,
                payload={"attempt": job.attempt},
            )
            session.flush()
            # Debounce: a newer push of the same PR is already queued or running
            # (it reviews the newest head), or the same head is already being
            # reviewed: this job closes without a review.
            newer = None if paused else superseded_by(session, job)
            if newer is not None:
                job.status = JobStatus.succeeded.value
                job.finished_at = utcnow()
                job.error = None
                audit(
                    session,
                    actor=ACTOR,
                    action="job_superseded",
                    entity_type="review_job",
                    entity_id=job.id,
                    job_id=job.id,
                    payload={
                        "newer_job_id": str(newer.id),
                        "newer_commit_sha": newer.commit_sha,
                    },
                )
                # marker on the winning job: if it dies, the latest head is re-queued
                audit(
                    session,
                    actor=ACTOR,
                    action="job_deferred_to",
                    entity_type="review_job",
                    entity_id=newer.id,
                    job_id=job.id,
                    payload={"closed_job_id": str(job.id)},
                )
            session.commit()  # releases the Postgres advisory lock
        if newer is not None:
            return

        # Global pause: mark the job done without reviewing (audited).
        if paused:
            job.status = JobStatus.succeeded.value
            job.finished_at = utcnow()
            job.error = None
            audit(
                session,
                actor=ACTOR,
                action="job_skipped_paused",
                entity_type="review_job",
                entity_id=job.id,
                job_id=job.id,
                payload={},
            )
            session.commit()
            return

        pr = session.get(PullRequest, job.pull_request_id)
        repo = session.get(Repository, pr.repository_id if pr else None)
        if pr is None or repo is None:
            raise RuntimeError(f"job {job_id} points at missing PR/repo rows")

        github = build_github_client(session, repo)
        repo_config = load_repo_config_github(github, repo.full_name)
        # teaching mode: the organisation's .github/.ido.yml wins, and an
        # unreadable GitHub keeps the last known teaching settings (fail closed)
        from ido.teaching.config import org_repo_installed, resolve_teaching, snapshot_of

        resolve_teaching(
            github,
            repo.full_name,
            repo_config,
            snapshot_of(repo),
            org_access=org_repo_installed(session, repo),
        )
        if repo_config.teaching is not None and repo_config.teaching.instructors:
            # pin instructor logins to GitHub account ids now, at review time, so
            # a later rename and re-registration of a login changes nothing
            from ido.teaching.gating import instructor_ids

            instructor_ids(repo, repo_config.teaching)
        if repo_config.issues:
            audit(
                session,
                actor=ACTOR,
                action="repo_config_issues",
                entity_type="repository",
                entity_id=repo.id,
                job_id=job.id,
                payload={"issues": repo_config.issues},
            )

        # TR-005 routing (one model per agent) behind the BR-009 cost caps
        guard = BudgetGuard.for_job(
            session, review_job_id=job.id, installation_id=repo.installation_id
        )
        if get_settings().static_only:
            # IDO_STATIC_ONLY: Semgrep/CodeQL only, no key needed; the pipeline
            # never calls this client (NoLLM raises if it ever did)
            router = ModelRouter.single(NoLLM())
        else:
            router = budget_router(build_router(), guard)

        # Self-serve plan limit (ido.billing.plans), checked once the repository config
        # and the model routing are known: over it, no review and no charge; one clear PR
        # comment per month and a dashboard banner instead.
        if _plan_refused(session, github, job, pr, repo):
            return
        result = run_pipeline(
            session,
            job=job,
            pull_request=pr,
            repository=repo,
            llm=router.default,
            github=github,
            repo_config=repo_config,
            router=router,
            budget=guard,
        )
        guard.flush(session)
        _release_if_no_model_call(session, job, guard)
        _observe_outcomes(session, github, job, pr, repo)
        job.status = JobStatus.succeeded.value
        job.finished_at = utcnow()
        job.error = None
        audit(
            session,
            actor=ACTOR,
            action="job_finished",
            entity_type="review_job",
            entity_id=job.id,
            job_id=job.id,
            payload={
                "review_id": result.review_id,
                "posted": result.posted,
                "inline": result.posted_inline,
                "stored_findings": result.stored_findings,
            },
        )
        session.commit()
    except ConfigurationError as exc:
        # Misconfiguration (no API key, no model) cannot succeed on retry:
        # mark the job dead at once instead of burning 3 retries.
        session.rollback()
        if guard is not None:
            _release_if_no_model_call(session, uuid.UUID(job_id), guard)
        job = session.get(ReviewJob, uuid.UUID(job_id))
        if job is not None:
            job.status = JobStatus.dead.value
            job.error = f"ConfigurationError: {exc}"[:2000]
            job.finished_at = utcnow()
            audit(
                session,
                actor=ACTOR,
                action="job_config_error",
                entity_type="review_job",
                entity_id=job.id,
                job_id=job.id,
                payload={"error": job.error},
            )
            session.commit()
        logger.error("job %s: configuration error, not retried: %s", job_id, exc)
    except Exception as exc:
        session.rollback()
        if guard is not None:
            guard.flush(session)  # money spent before the failure still counts
            _release_if_no_model_call(session, uuid.UUID(job_id), guard)
        job = session.get(ReviewJob, uuid.UUID(job_id))
        if job is not None:
            job.status = JobStatus.failed.value
            job.error = f"{type(exc).__name__}: {exc}"[:2000]
            job.finished_at = utcnow()
            audit(
                session,
                actor=ACTOR,
                action="job_failed",
                entity_type="review_job",
                entity_id=job.id,
                job_id=job.id,
                payload={"error": job.error, "attempt": job.attempt},
            )
            session.commit()
        raise
    finally:
        session.close()


def _release_if_no_model_call(
    session: Session, job: ReviewJob | uuid.UUID, guard: BudgetGuard
) -> None:
    """A review that made no model call (static-only, caps reached, repo disabled, a
    failure before the first call) does not use the team's plan allowance."""
    if guard.calls or guard.carried_usd > 0:
        return  # a model was called (in this attempt or an earlier one)
    from ido.billing.plans import release_review

    job_id = job.id if isinstance(job, ReviewJob) else job
    if release_review(session, job_id):
        session.commit()


def _plan_refused(
    session: Session, github: GitHubClient, job: ReviewJob, pr: PullRequest, repo: Repository
) -> bool:
    """True when the team's plan does not allow this review (the job is closed here)."""
    from ido.billing.plans import reserve_review

    decision = reserve_review(session, job_id=job.id, repository=repo)
    if decision.allowed:
        session.commit()  # the reservation counts even if the review later fails
        return False
    job.status = JobStatus.succeeded.value
    job.finished_at = utcnow()
    job.error = None
    tenant_id = decision.tenant.id if decision.tenant is not None else None
    audit(
        session,
        actor=ACTOR,
        action="job_skipped_plan_limit",
        entity_type="review_job",
        entity_id=job.id,
        job_id=job.id,
        payload={"reason": decision.reason, "tenant_id": tenant_id, "period": decision.period},
    )
    session.commit()
    _post_plan_note(
        session, github, job, pr, repo, decision.reason, decision.period, decision.message
    )
    return True


def _post_plan_note(
    session: Session,
    github: GitHubClient,
    job: ReviewJob,
    pr: PullRequest,
    repo: Repository,
    reason: str,
    period: str,
    message: str,
) -> None:
    """At most one plan note per PR, reason and month (audit-checked), best effort."""
    from ido.db.models import AuditEvent
    from ido.github.sanitize import sanitize_comment

    entity_id = f"{pr.id}:{reason}:{period}"
    already = session.scalar(
        select(AuditEvent.id).where(
            AuditEvent.action == "plan_note_posted",
            AuditEvent.entity_type == "pull_request",
            AuditEvent.entity_id == entity_id,
        )
    )
    if already is not None:
        return
    try:
        github.post_issue_comment(repo.full_name, pr.number, sanitize_comment(message))
    except Exception:  # noqa: BLE001 - the note is a courtesy; the job is already closed
        logger.exception("could not post the plan note on %s#%s", repo.full_name, pr.number)
        session.rollback()
        return
    audit(
        session,
        actor=ACTOR,
        action="plan_note_posted",
        entity_type="pull_request",
        entity_id=entity_id,
        job_id=job.id,
        payload={"reason": reason, "period": period},
    )
    session.commit()


def _observe_outcomes(
    session: Session, github: GitHubClient, job: ReviewJob, pr: PullRequest, repo: Repository
) -> None:
    """Acceptance tracking (ido.outcomes): after a push is reviewed, check
    whether earlier findings' flagged lines changed. File reads only, no model
    calls; a failure here never fails the review."""
    from ido.outcomes import observe_after_review

    try:
        with session.begin_nested():
            observe_after_review(
                session,
                github,
                job_id=job.id,
                commit_sha=job.commit_sha,
                pull_request=pr,
                repository=repo,
            )
    except Exception:  # noqa: BLE001 - tracking must never fail a review
        logger.exception("outcome tracking failed for job %s", job.id)


def on_review_job_death(rq_job, connection, exc_type, exc_value, traceback) -> None:
    """RQ on_failure callback: retries exhausted → dead + one polite note.

    RQ 2.x calls ``on_failure`` on EVERY failed attempt, before it decides on a
    retry (``rq.worker.base`` runs ``execute_failure_callback`` and only then
    ``handle_job_failure``, which consumes ``retries_left``). With retries left
    this attempt is not the last one: marking the job dead and posting the note
    here would announce a failure that the retry may still fix (review of PR #47).
    A STOPPED job (``rq job stop`` / ``send_stop_job_command``) is never retried
    by RQ, whatever ``retries_left`` says, so it is dead now.
    """
    retries_left = getattr(rq_job, "retries_left", None)
    if isinstance(retries_left, int) and retries_left > 0 and not _rq_stopped(rq_job):
        logger.info(
            "review job %s failed, %d retr%s left: not dead yet",
            getattr(rq_job, "args", None),
            retries_left,
            "y" if retries_left == 1 else "ies",
        )
        return
    session = get_session_factory()()
    try:
        job_id = rq_job.args[0]
        job = session.get(ReviewJob, uuid.UUID(str(job_id)))
        if job is None:
            return
        job.status = JobStatus.dead.value
        job.error = f"{exc_type.__name__ if exc_type else 'unknown'}: {exc_value}"[:2000]
        job.finished_at = utcnow()
        audit(
            session,
            actor=ACTOR,
            action="job_dead",
            entity_type="review_job",
            entity_id=job.id,
            job_id=job.id,
            payload={"error": job.error},
        )
        session.commit()

        # pushes that deferred to this job must not stay unreviewed
        try:
            from ido.review.incremental import requeue_superseded

            requeue_superseded(session, job)
        except Exception:  # noqa: BLE001 - best effort; the failure note still goes out
            logger.exception("could not re-queue the superseded review of job %s", job.id)
            session.rollback()

        _post_failure_note(session, job)
    except Exception:  # noqa: BLE001 - a broken death handler must never raise into RQ
        logger.exception("death handler failed for job %s", rq_job.args)
        session.rollback()
    finally:
        session.close()


class JobStopped(Exception):
    """The RQ job was stopped by an operator (no retry follows)."""


def on_review_job_stopped(rq_job, connection) -> None:
    """RQ on_stopped callback: a stopped job is not retried, so it is dead now.
    (RQ 2.12 runs on_stopped, not on_failure, when a work horse is stopped.)"""
    on_review_job_death(rq_job, connection, JobStopped, JobStopped("stopped by an operator"), None)


def _rq_stopped(rq_job) -> bool:
    """True when RQ reports the job STOPPED (then no retry follows)."""
    get_status = getattr(rq_job, "get_status", None)
    status = None
    if callable(get_status):
        try:
            status = get_status(refresh=True)
        except Exception:  # noqa: BLE001 - Redis hiccup: use the cached status
            status = getattr(rq_job, "_status", None)
    else:
        status = getattr(rq_job, "_status", None)
    return str(getattr(status, "value", status)) == "stopped"


# exception class name (the prefix of ReviewJob.error) -> what a PR may be told
_PUBLIC_REASONS = (
    (
        ("LLMError", "Timeout", "APIConnectionError", "RateLimitError", "ServiceUnavailable"),
        "the AI model did not answer",
    ),
    (("BudgetExceeded",), "the spend limit for reviews was reached"),
    (("GitHubError",), "the GitHub API returned an error"),
    (("JobTimeoutException",), "the review ran out of time"),
)


def public_failure_reason(error: str | None) -> str:
    """A category for the public PR note, never the exception text itself.

    Red team (docs/BREAK_REPORT.md): the note used to quote ``job.error``, so a
    database or network error put internal host names, users and URLs into a
    comment on a possibly public repository. The full error stays in the job
    row, the audit log and the dashboard; the note carries the job reference."""
    name = (error or "").split(":", 1)[0].strip()
    for names, reason in _PUBLIC_REASONS:
        if any(n in name for n in names):
            return reason
    return "an internal error"


def _post_failure_note(session: Session, job: ReviewJob) -> None:
    """One polite PR note per (PR, commit) — 'at most once' via audit check."""
    from ido.db.models import AuditEvent
    from ido.github.client import GitHubClient
    from ido.github.sanitize import code_span, sanitize_comment

    pr = session.get(PullRequest, job.pull_request_id)
    if pr is None:
        return
    entity_id = f"{pr.id}:{job.commit_sha}"
    already = session.scalar(
        select(AuditEvent.id).where(
            AuditEvent.action == "failure_note_posted",
            AuditEvent.entity_type == "pull_request",
            AuditEvent.entity_id == entity_id,
        )
    )
    if already is not None:
        return

    repo = session.get(Repository, pr.repository_id)
    if repo is None:
        return
    settings = get_settings()
    github = (
        GitHubClient(pat_token=settings.github_token)
        if settings.github_token
        else GitHubClient(installation_id=_installation_github_id(session, repo))
    )
    from ido.db.models import Review, ReviewStatus

    # an unclear post keeps its claim (review/post_claim.py): it may be on GitHub
    maybe_posted = session.scalar(
        select(Review.id).where(
            Review.review_job_id == job.id,
            Review.status.in_((ReviewStatus.posting.value, ReviewStatus.posted.value)),
        )
    )
    outcome = (
        "A review may still have been posted above."
        if maybe_posted is not None
        else "No findings were posted."
    )
    body = sanitize_comment(
        "Ido could not complete this review after several attempts "
        f"({public_failure_reason(job.error)}; reference {code_span(str(job.id)[:8], 20)}). "
        f"{outcome}\n\n"
        "Re-request with a new push, or comment `/ido review` once available."
    )
    github.post_issue_comment(repo.full_name, pr.number, body)
    audit(
        session,
        actor=ACTOR,
        action="failure_note_posted",
        entity_type="pull_request",
        entity_id=entity_id,
        job_id=job.id,
        payload={"commit_sha": job.commit_sha},
    )
    session.commit()


def _installation_github_id(session: Session, repo: Repository) -> int:
    installation = session.get(Installation, repo.installation_id)
    if installation is None:
        raise RuntimeError(f"repository {repo.full_name} has no installation row")
    return installation.installation_id

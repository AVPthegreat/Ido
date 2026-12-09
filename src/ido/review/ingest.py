"""Webhook/manual-trigger ingestion: payload → installation/repo/PR rows → job.

Steps 1–3 of the slice (plan Section 3) minus HMAC (that's the router's job,
it needs the raw body). Idempotency: delivery GUID dedupe happens in the
router before this module runs; this module is pure upsert + enqueue.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.db.models import Delivery, Installation, PullRequest, Repository, ReviewJob, utcnow
from ido.github.webhook_payloads import GHOST_LOGIN
from ido.queue.enqueue import enqueue_review_job

ACTOR = "ido-api"
PROCESSED_ACTIONS = {"opened", "synchronize", "reopened", "ready_for_review"}


def record_delivery(
    session: Session, *, delivery_guid: str, event: str, action: str | None, payload_sha256: str
) -> bool:
    """Insert the delivery row; False if this GUID was already processed."""
    exists = session.scalar(select(Delivery.id).where(Delivery.delivery_guid == delivery_guid))
    if exists is not None:
        return False
    session.add(
        Delivery(
            delivery_guid=delivery_guid,
            event=event,
            action=action,
            payload_sha256=payload_sha256,
        )
    )
    return True


def upsert_installation(session: Session, payload: dict) -> Installation:
    inst_data = payload["installation"]
    installation = session.scalar(
        select(Installation).where(Installation.installation_id == inst_data["id"])
    )
    if installation is None:
        installation = Installation(
            installation_id=inst_data["id"],
            account_login=(inst_data.get("account") or {}).get("login") or "unknown",
            account_type=(inst_data.get("account") or {}).get("type") or "Organization",
        )
        session.add(installation)
    else:
        installation.account_login = (inst_data.get("account") or {}).get(
            "login"
        ) or installation.account_login
    session.flush()
    return installation


def upsert_repository(session: Session, payload: dict, installation: Installation) -> Repository:
    repo_data = payload["repository"]
    repo = session.scalar(select(Repository).where(Repository.github_repo_id == repo_data["id"]))
    if repo is None:
        repo = Repository(
            github_repo_id=repo_data["id"],
            installation_id=installation.id,
            full_name=repo_data["full_name"],
            default_branch=repo_data.get("default_branch") or "main",
        )
        session.add(repo)
    else:
        repo.full_name = repo_data["full_name"]
        repo.installation_id = installation.id
    session.flush()
    return repo


def _account_id(user: object) -> int | None:
    uid = user.get("id") if isinstance(user, dict) else None
    return uid if isinstance(uid, int) and not isinstance(uid, bool) and uid > 0 else None


def upsert_pull_request(session: Session, payload: dict, repository: Repository) -> PullRequest:
    pr_data = payload["pull_request"]
    number = pr_data["number"]
    pr = session.scalar(
        select(PullRequest).where(
            PullRequest.repository_id == repository.id, PullRequest.number == number
        )
    )
    head = pr_data.get("head") or {}
    base = pr_data.get("base") or {}
    # a PR by a deleted account has "user": null (GitHub shows "ghost")
    user = pr_data.get("user")
    author_login = (user or {}).get("login") or (GHOST_LOGIN if user is None else "")
    head_sha = head.get("sha") or ""
    if pr is None:
        pr = PullRequest(
            repository_id=repository.id,
            number=number,
            head_sha=head_sha,
            base_sha=base.get("sha") or "",
            head_ref=head.get("ref") or "",
            base_ref=base.get("ref") or "",
            state=pr_data.get("state") or "open",
            author_login=author_login,
            author_github_id=_account_id(user),
            title=pr_data.get("title") or "",
        )
        session.add(pr)
    else:
        if pr.author_github_id is None:  # rows from before teaching_0001
            pr.author_github_id = _account_id(user)
        pr.head_sha = head_sha or pr.head_sha
        pr.base_sha = base.get("sha") or pr.base_sha
        pr.state = pr_data.get("state") or pr.state
        pr.title = pr_data.get("title") or pr.title
        pr.updated_at = utcnow()
    session.flush()
    return pr


def create_review_job(
    session: Session,
    pr: PullRequest,
    *,
    trigger: str,
    delivery_guid: str | None = None,
) -> ReviewJob:
    job = ReviewJob(
        pull_request_id=pr.id,
        trigger=trigger,
        github_delivery_id=delivery_guid,
        commit_sha=pr.head_sha,
    )
    session.add(job)
    session.flush()
    audit(
        session,
        actor=ACTOR,
        action="job_created",
        entity_type="review_job",
        entity_id=job.id,
        job_id=job.id,
        payload={"trigger": trigger, "pull_request_id": pr.id, "commit_sha": job.commit_sha},
    )
    return job


def ingest_webhook(session: Session, *, payload: dict, delivery_guid: str) -> ReviewJob | None:
    """Full steps 2–3 for a pull_request payload. None if not processed."""
    from ido.core.config import get_settings

    action = payload.get("action", "")
    if action not in PROCESSED_ACTIONS:
        return None
    if (payload.get("pull_request") or {}).get("draft") and action != "ready_for_review":
        return None  # draft PRs: wait for ready_for_review

    installation = upsert_installation(session, payload)
    repository = upsert_repository(session, payload, installation)
    pr = upsert_pull_request(session, payload, repository)

    # Kill switches: global pause / repo deactivated (is_active=false).
    if get_settings().paused:
        audit(
            session,
            actor=ACTOR,
            action="paused_dropped",
            entity_type="pull_request",
            entity_id=pr.id,
            payload={"delivery": delivery_guid},
        )
        session.commit()
        return None
    if not repository.is_active:
        audit(
            session,
            actor=ACTOR,
            action="repo_deactivated",
            entity_type="pull_request",
            entity_id=pr.id,
            payload={"repository": repository.full_name},
        )
        session.commit()
        return None

    job = create_review_job(session, pr, trigger="webhook", delivery_guid=delivery_guid)
    audit(
        session,
        actor=ACTOR,
        action="webhook_received",
        entity_type="pull_request",
        entity_id=pr.id,
        job_id=job.id,
        payload={"action": action, "delivery": delivery_guid, "number": pr.number},
    )
    # Enqueue BEFORE committing: if Redis is down the whole transaction rolls
    # back and GitHub's redelivery (same GUID) reprocesses cleanly instead of
    # being deduped into a lost job. The tiny race — worker reads a job row
    # milliseconds before commit — self-heals via RQ retries.
    enqueue_review_job(str(job.id))
    session.commit()
    audit(
        session,
        actor=ACTOR,
        action="job_enqueued",
        entity_type="review_job",
        entity_id=job.id,
        job_id=job.id,
        payload={"queue": "review"},
    )
    session.commit()
    return job

"""Pre-post claim: at most one review per PR head reaches GitHub.

Two jobs can review one head at the same time by design: a forced `/ido review`
by a writer does not defer to a webhook job (incremental.superseded_by). The
unique index on (pull_request_id, commit_sha) used to cover only 'posted' rows,
so it fired after BOTH reviews were on GitHub. Now a review claims its head
first: status 'posting' is committed before the GitHub call, and the unique
index (alembic review_0001) covers 'posting' and 'posted', so the second claim
fails and that job skips without posting.

Crash recovery: a 'posting' row may be reclaimed when
- it belongs to an earlier attempt of the SAME job (RQ runs one attempt at a
  time, so that attempt is over), or
- it is older than IDO_JOB_TIMEOUT_SECONDS (RQ has killed that worker by then).

Unclear outcomes (review of PR #47): a post that fails is released at once
(`settle_failed_post`) ONLY when the error proves GitHub created nothing: a 4xx
answer (validation, permission, rate limit) or a connection that never opened.
A read timeout, a 5xx after the write, a job timeout or a killed worker may have
posted the review, so the claim is KEPT. Before any reclaim re-posts, the PR's
reviews are listed (`find_posted_review`): a review on the claimed head whose
body is exactly the claimed summary (this app's own text) is ADOPTED: the stale
row becomes 'posted' with that GitHub id, and nothing is posted again. If the
list itself fails the reclaim stops (the job fails and retries later): an
unknown outcome is never resolved by posting a second time.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any, Protocol

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import get_settings
from ido.db.models import Review, ReviewJob, ReviewStatus, utcnow_naive
from ido.github.client import GitHubError
from ido.github.render_guard import guard

logger = logging.getLogger(__name__)

ACTOR = "ido-worker"
_HELD = (ReviewStatus.posted.value, ReviewStatus.posting.value)

# connection never opened: the request was not sent, so nothing was created
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class _ListsReviews(Protocol):
    def list_reviews(self, repo_full_name: str, number: int) -> list[dict[str, Any]]: ...


def post_failed_cleanly(exc: BaseException) -> bool:
    """True only when `exc` proves the review was NOT created on GitHub."""
    if isinstance(exc, GitHubError):
        # 4xx: GitHub refused the request (408 is a timeout: unknown)
        return 400 <= exc.status < 500 and exc.status != 408
    return isinstance(exc, _NOT_SENT)


def _norm(text: str) -> str:
    return text.replace("\r\n", "\n").strip()


def find_posted_review(
    github: _ListsReviews,
    *,
    repo_full_name: str,
    pr_number: int,
    head_sha: str,
    summary: str | None,
) -> int | None:
    """The GitHub id of a review already on `head_sha` with this exact summary
    (what an unclear earlier post sent), else None. Raises if GitHub can't be read."""
    if not summary:
        return None
    sent = _norm(guard(summary, where="review_summary"))
    for item in github.list_reviews(repo_full_name, pr_number):
        if item.get("commit_id") != head_sha:
            continue
        if _norm(str(item.get("body") or "")) == sent and isinstance(item.get("id"), int):
            return int(item["id"])
    return None


def _holder(session: Session, review: Review) -> Review | None:
    return session.scalar(
        select(Review)
        .where(
            Review.pull_request_id == review.pull_request_id,
            Review.commit_sha == review.commit_sha,
            Review.status.in_(_HELD),
            Review.id != review.id,
        )
        .limit(1)
        .execution_options(populate_existing=True)
    )


def _reclaimable(other: Review, review: Review) -> bool:
    if other.status != ReviewStatus.posting.value:
        return False  # posted is final
    if other.review_job_id == review.review_job_id:
        return True  # an earlier attempt of this same job: it is over
    stale = utcnow_naive() - timedelta(seconds=max(get_settings().job_timeout_seconds, 60))
    claimed = other.claimed_at
    if claimed is not None and claimed.tzinfo is not None:
        claimed = claimed.replace(tzinfo=None)
    return claimed is None or claimed < stale


def claim_post(
    session: Session,
    review: Review,
    *,
    job: ReviewJob,
    github: _ListsReviews,
    repo_full_name: str,
    pr_number: int,
) -> Review | None:
    """Claim `review`'s head for posting. None = claimed (status 'posting',
    committed); else the review that holds the head (posted, a live claim, or an
    earlier claim whose unclear post turned out to have landed: adopted)."""
    session.commit()  # the caller's pending state is kept whatever happens below
    for _ in range(2):
        other = _holder(session, review)
        if other is not None:
            if not _reclaimable(other, review):
                return other
            # the earlier post may have landed (timeout, 5xx, killed worker): look first
            landed = find_posted_review(  # raises when GitHub can't be read: no re-post
                github,
                repo_full_name=repo_full_name,
                pr_number=pr_number,
                head_sha=other.commit_sha,
                summary=other.summary,
            )
            if landed is not None:
                other.status = ReviewStatus.posted.value
                other.comment_id = landed
                audit(
                    session,
                    actor=ACTOR,
                    action="post_claim_adopted",
                    entity_type="review",
                    entity_id=other.id,
                    job_id=job.id,
                    payload={"github_review_id": landed, "commit_sha": other.commit_sha},
                )
                session.commit()
                return other
            other.status = ReviewStatus.failed.value
            audit(
                session,
                actor=ACTOR,
                action="post_claim_reclaimed",
                entity_type="review",
                entity_id=other.id,
                job_id=job.id,
                payload={
                    "stale_review_id": other.id,
                    "claimed_at": other.claimed_at.isoformat() if other.claimed_at else None,
                },
            )
        review.status = ReviewStatus.posting.value
        review.claimed_at = utcnow_naive()
        try:
            session.commit()
            return None
        except IntegrityError:
            session.rollback()  # another worker claimed it first: look again
    other = _holder(session, review)
    if other is None:
        raise RuntimeError(f"could not claim review {review.id} for posting")
    return other


def settle_failed_post(
    session: Session, review: Review, exc: BaseException, *, job: ReviewJob
) -> None:
    """The post raised. Free the head only if nothing can have been created;
    otherwise keep the claim (audited) for the next claimer to verify on GitHub."""
    if post_failed_cleanly(exc):
        release_claim(session, review)
        return
    try:
        session.rollback()
        audit(
            session,
            actor=ACTOR,
            action="post_outcome_unknown",
            entity_type="review",
            entity_id=review.id,
            job_id=job.id,
            payload={"error_type": type(exc).__name__, "commit_sha": review.commit_sha},
        )
        session.commit()
    except Exception:  # noqa: BLE001 - the original error is what matters
        logger.exception("could not audit the unclear post of review %s", review.id)
        session.rollback()


def release_claim(session: Session, review: Review) -> None:
    """The post was refused: free the head (status 'failed') so a retry can post."""
    try:
        session.rollback()
        if review.status == ReviewStatus.posting.value:
            review.status = ReviewStatus.failed.value
            session.commit()
    except Exception:  # noqa: BLE001 - the original error is what matters
        logger.exception("could not release the post claim of review %s", review.id)
        session.rollback()

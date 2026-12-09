"""Pre-post claim: at most one review per PR head reaches GitHub.

Two jobs can review one head at the same time by design: a forced `/ido review`
by a writer does not defer to a webhook job (incremental.superseded_by). The
unique index on (pull_request_id, commit_sha) used to cover only 'posted' rows,
so it fired after BOTH reviews were on GitHub. Now a review claims its head
first: status 'posting' is committed before the GitHub call, and the unique
index (alembic review_0001) covers 'posting' and 'posted', so the second claim
fails and that job skips without posting.

Crash recovery: a 'posting' row is reclaimed (marked 'failed', audited) when
- it belongs to an earlier attempt of the SAME job (RQ runs one attempt at a
  time, so that attempt is over), or
- it is older than IDO_JOB_TIMEOUT_SECONDS (RQ has killed that worker by then).
A post that raises releases its own claim (`release_claim`), so an RQ retry can
post; only a killed worker leaves a claim behind.
"""

from __future__ import annotations

import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import get_settings
from ido.db.models import Review, ReviewJob, ReviewStatus, utcnow_naive

logger = logging.getLogger(__name__)

ACTOR = "ido-worker"
_HELD = (ReviewStatus.posted.value, ReviewStatus.posting.value)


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


def claim_post(session: Session, review: Review, *, job: ReviewJob) -> Review | None:
    """Claim `review`'s head for posting. None = claimed (status 'posting',
    committed); else the review that holds the head (posted, or a live claim)."""
    session.commit()  # the caller's pending state is kept whatever happens below
    for _ in range(2):
        other = _holder(session, review)
        if other is not None:
            if not _reclaimable(other, review):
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


def release_claim(session: Session, review: Review) -> None:
    """The post raised: free the head (status 'failed') so a retry can post."""
    try:
        session.rollback()
        if review.status == ReviewStatus.posting.value:
            review.status = ReviewStatus.failed.value
            session.commit()
    except Exception:  # noqa: BLE001 - the original error is what matters
        logger.exception("could not release the post claim of review %s", review.id)
        session.rollback()

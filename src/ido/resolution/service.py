"""Human resolution workflow (BR-007, TR-008, US-006; audit: BR-008, TR-009).

One function, `apply_resolution`, is the only way a finding's human status
changes. The REST API and the `/ido` PR-comment commands both call it, so the
rules hold whichever door a reviewer uses:

  - a reason is mandatory for every action (the spec makes it mandatory on
    dismiss; we require it everywhere so the audit trail always says why)
  - transitions: OPEN -> RESOLVED | DISMISSED | FALSE_POSITIVE;
    any closed status -> REOPENED (back to OPEN). Anything else is a 409.
  - only findings the gate let through (not `rejected`) can be resolved:
    a rejected finding was never shown to a human
  - every decision appends one `resolutions` row and one `audit_events` row
    in the same transaction (both append-only)
  - DISMISSED / FALSE_POSITIVE teach the learnings store, so the same false
    positive is suppressed on the next push; REOPENED forgets that learning
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.errors import IdoError
from ido.db.models import Finding, Learning, PullRequest, Review
from ido.db.models_human import FindingState, FindingStatus, Resolution, ResolutionAction
from ido.verify.learnings import LINE_BUCKET, fingerprint

REASON_MIN = 3
REASON_MAX = 1000

_TARGET_STATUS = {
    ResolutionAction.resolved: FindingStatus.resolved,
    ResolutionAction.dismissed: FindingStatus.dismissed,
    ResolutionAction.false_positive: FindingStatus.false_positive,
    ResolutionAction.reopened: FindingStatus.open,
}
_TEACHES_LEARNING = {ResolutionAction.dismissed, ResolutionAction.false_positive}
HUMAN_LEARNING_SOURCE = "human"


class ResolutionError(IdoError):
    """Expected refusal; `code` and `http_status` map straight to the API error."""

    def __init__(self, code: str, message: str, http_status: int) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


@dataclass
class ResolutionOutcome:
    finding: Finding
    resolution: Resolution
    previous_status: FindingStatus
    status: FindingStatus
    learning_id: int | None


def _naive_utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def current_status(session: Session, finding_id: int) -> FindingStatus:
    state = session.get(FindingState, finding_id)
    return FindingStatus(state.status) if state else FindingStatus.open


def clean_reason(reason: str | None) -> str:
    text = " ".join((reason or "").split())  # collapse whitespace/newlines
    if len(text) < REASON_MIN:
        raise ResolutionError(
            "REASON_REQUIRED",
            f"A reason of at least {REASON_MIN} characters is required.",
            400,
        )
    if len(text) > REASON_MAX:
        raise ResolutionError(
            "REASON_TOO_LONG", f"The reason must be at most {REASON_MAX} characters.", 400
        )
    return text


def _check_transition(previous: FindingStatus, action: ResolutionAction) -> None:
    if action is ResolutionAction.reopened:
        if previous is FindingStatus.open:
            raise ResolutionError("INVALID_TRANSITION", "The finding is already open.", 409)
        return
    if previous is not FindingStatus.open:
        raise ResolutionError(
            "INVALID_TRANSITION",
            f"The finding is already {previous.value}; reopen it first.",
            409,
        )


def _repository_id_for(session: Session, finding: Finding) -> int:
    repo_id = session.scalar(
        select(PullRequest.repository_id)
        .join(Review, Review.pull_request_id == PullRequest.id)
        .where(Review.id == finding.review_id)
    )
    if repo_id is None:  # pragma: no cover - FK guarantees it
        raise ResolutionError("NOT_FOUND", "Finding has no pull request.", 404)
    return int(repo_id)


def _teach(session: Session, repository_id: int, finding: Finding) -> int:
    existing = session.scalar(
        select(Learning).where(
            Learning.repository_id == repository_id,
            Learning.source == HUMAN_LEARNING_SOURCE,
            Learning.source_ref == finding.external_key,
        )
    )
    if existing is not None:
        return existing.id
    learning = Learning(
        repository_id=repository_id,
        file_path=finding.file_path,
        line_bucket=finding.line_start // LINE_BUCKET,
        fingerprint=fingerprint(finding.title),
        source=HUMAN_LEARNING_SOURCE,
        source_ref=finding.external_key,
    )
    session.add(learning)
    session.flush()
    return learning.id


def _forget(session: Session, repository_id: int, finding: Finding) -> int:
    rows = session.scalars(
        select(Learning).where(
            Learning.repository_id == repository_id,
            Learning.source == HUMAN_LEARNING_SOURCE,
            Learning.source_ref == finding.external_key,
        )
    ).all()
    for row in rows:
        session.delete(row)
    return len(rows)


def apply_resolution(
    session: Session,
    *,
    finding: Finding,
    action: ResolutionAction | str,
    reason: str | None,
    actor: str,
    via: str,
) -> ResolutionOutcome:
    """Validate, record, audit and project one human decision. Caller commits."""
    try:
        action = ResolutionAction(action)
    except ValueError:
        allowed = ", ".join(a.value for a in ResolutionAction)
        raise ResolutionError(
            "INVALID_RESOLUTION", f"resolution must be one of: {allowed}.", 400
        ) from None
    text = clean_reason(reason)
    if finding.gate_status == "rejected":
        raise ResolutionError(
            "FINDING_NOT_ACTIONABLE",
            "This finding was rejected by the verification gate and never posted; "
            "there is nothing to resolve.",
            422,
        )

    # Serialize concurrent decisions on the same finding (row lock on PG).
    session.execute(select(Finding.id).where(Finding.id == finding.id).with_for_update())
    previous = current_status(session, finding.id)
    _check_transition(previous, action)
    status = _TARGET_STATUS[action]

    resolution = Resolution(
        finding_id=finding.id,
        resolution=action.value,
        previous_status=previous.value,
        reason=text,
        resolved_by=actor,
        via=via,
    )
    session.add(resolution)
    session.flush()

    state = session.get(FindingState, finding.id)
    if state is None:
        state = FindingState(finding_id=finding.id)
        session.add(state)
    state.status = status.value
    state.last_resolution_id = resolution.id
    state.updated_at = _naive_utc()

    repository_id = _repository_id_for(session, finding)
    learning_id: int | None = None
    forgotten = 0
    if action in _TEACHES_LEARNING:
        learning_id = _teach(session, repository_id, finding)
    elif action is ResolutionAction.reopened:
        forgotten = _forget(session, repository_id, finding)

    pull_request_id = session.scalar(
        select(Review.pull_request_id).where(Review.id == finding.review_id)
    )
    audit(
        session,
        actor=actor,
        action=f"finding_{action.value.lower()}",
        entity_type="finding",
        entity_id=finding.id,
        payload={
            "finding": finding.external_key,
            "pull_request_id": pull_request_id,
            "resolution_id": resolution.id,
            "resolution": action.value,
            "previous_status": previous.value,
            "status": status.value,
            "reason": text,
            "via": via,
            "learning_id": learning_id,
            "learnings_forgotten": forgotten,
        },
    )
    session.flush()
    return ResolutionOutcome(
        finding=finding,
        resolution=resolution,
        previous_status=previous,
        status=status,
        learning_id=learning_id,
    )

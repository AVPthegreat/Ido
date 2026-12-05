"""Intake: signature check, dedupe by fingerprint, per-repo daily cap.

Signatures (HMAC-SHA256 over the RAW body, constant-time compare):
  - `X-Ido-Signature: sha256=<hex>`  (generic senders; same scheme as GitHub)
  - `Sentry-Hook-Signature: <hex>`   (Sentry integration webhooks)
The secret is read from settings (IDO_PRODFIX_WEBHOOK_SECRET) and never logged
or echoed.
"""

from __future__ import annotations

import hashlib
import hmac
import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.ids import short_id
from ido.db.models_prodfix import IncidentStatus, ProductionIncident
from ido.prodfix.events import ProductionError

logger = logging.getLogger("ido.prodfix.intake")

ACTOR = "ido-prodfix"


def sign(secret: str, body: bytes) -> str:
    """The `X-Ido-Signature` value for a body (tests, the demo sender)."""
    return "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()


def verify(secret: str, body: bytes, ido_sig: str | None, sentry_sig: str | None) -> bool:
    """True only for a valid signature in one of the two accepted headers."""
    if not secret:
        return False
    digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    if ido_sig and hmac.compare_digest("sha256=" + digest, ido_sig.strip()):
        return True
    return bool(sentry_sig) and hmac.compare_digest(digest, (sentry_sig or "").strip())


@dataclass
class IntakeResult:
    status: str  # accepted | duplicate | rate_limited
    incident: ProductionIncident


def _utc_day_start() -> datetime:
    now = datetime.now(UTC).replace(tzinfo=None)
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def record_error(session: Session, err: ProductionError, *, max_per_repo_day: int) -> IntakeResult:
    """Insert a new incident, or count a repeat of a known one.

    Returns `accepted` only for a NEW fingerprint under the repo's daily cap:
    that is the one case where the caller enqueues a fix job. A repeat (also
    one that lost an insert race) is `duplicate` and never starts work.
    """
    fp = err.fingerprint()
    existing = session.scalar(
        select(ProductionIncident).where(
            ProductionIncident.repository_full_name == err.repository,
            ProductionIncident.fingerprint == fp,
        )
    )
    if existing is not None:
        return _bump(session, existing)

    started_today = session.scalar(
        select(func.count(ProductionIncident.id)).where(
            ProductionIncident.repository_full_name == err.repository,
            ProductionIncident.created_at >= _utc_day_start(),
            ProductionIncident.status != IncidentStatus.rate_limited.value,
        )
    )
    over_cap = int(started_today or 0) >= max_per_repo_day
    incident = ProductionIncident(
        external_key=short_id("PF"),
        repository_full_name=err.repository,
        fingerprint=fp,
        source=err.source,
        error_type=err.error_type,
        message=err.message,
        release_sha=err.release_sha,
        environment=err.environment,
        frames=[f.to_dict() for f in err.frames],
        status=(IncidentStatus.rate_limited if over_cap else IncidentStatus.received).value,
        evidence={},
        decision={},
    )
    try:
        with session.begin_nested():
            session.add(incident)
            session.flush()
    except IntegrityError:  # a concurrent delivery of the same error won the insert
        winner = session.scalar(
            select(ProductionIncident).where(
                ProductionIncident.repository_full_name == err.repository,
                ProductionIncident.fingerprint == fp,
            )
        )
        if winner is None:
            raise
        return _bump(session, winner)
    audit(
        session,
        actor=ACTOR,
        action="prodfix_error_received",
        entity_type="production_incident",
        entity_id=incident.external_key,
        payload={
            "repository": err.repository,
            "error_type": err.error_type,
            "fingerprint": fp,
            "release_sha": err.release_sha,
            "rate_limited": over_cap,
        },
    )
    session.commit()
    return IntakeResult("rate_limited" if over_cap else "accepted", incident)


def _bump(session: Session, incident: ProductionIncident) -> IntakeResult:
    incident.occurrences = (incident.occurrences or 0) + 1
    incident.last_seen_at = datetime.now(UTC).replace(tzinfo=None)
    session.commit()
    return IntakeResult("duplicate", incident)

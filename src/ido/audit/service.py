"""Audit service: append-only event log for every step of every review.

Never raises into the caller's failure path — an audit write failing must not
abort a review job (the DB row insert happens in the same session/transaction
as the work being audited in Phase 1, so a rollback takes the event with it;
that trade keeps the design simple and the event truthful).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from ido.db.models import AuditEvent

_REDACT_KEY_MARKERS = ("token", "secret", "password", "private_key", "authorization")


def _redact(payload: dict[str, Any]) -> dict[str, Any]:
    """Drop obviously sensitive keys from payloads before persisting."""
    cleaned: dict[str, Any] = {}
    for key, value in payload.items():
        if any(marker in key.lower() for marker in _REDACT_KEY_MARKERS):
            cleaned[key] = "[REDACTED]"
        elif isinstance(value, dict):
            cleaned[key] = _redact(value)
        else:
            cleaned[key] = value
    return cleaned


def audit(
    session: Session,
    *,
    actor: str,
    action: str,
    entity_type: str,
    entity_id: str | int | uuid.UUID,
    job_id: uuid.UUID | None = None,
    payload: dict[str, Any] | None = None,
) -> AuditEvent:
    """Append one audit event. Caller commits (same transaction as the work)."""
    event = AuditEvent(
        actor=actor,
        action=action,
        entity_type=entity_type,
        entity_id=str(entity_id),
        job_id=job_id,
        payload=_redact(payload or {}),
    )
    session.add(event)
    return event

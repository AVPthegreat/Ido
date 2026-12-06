"""Live auto-merge kill switch (docs/prodfix.md "Kill switch").

Read from the database on EVERY merge decision (when the PR is opened, at
each merge check, and once more right before the merge call), so flipping it
stops merges already waiting for CI without a restart:

    ido prodfix kill-switch on  [--repo owner/name] --reason "..."
    ido prodfix kill-switch off [--repo owner/name]
    POST /api/admin/prodfix/kill-switch {"engaged": true, "repository": null}

Scope "global" stops every auto-merge; a repository scope stops one. The env
var IDO_PRODFIX_KILL_SWITCH is an additional hard off. Fail closed: when the
switch cannot be read, it counts as engaged.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import Settings
from ido.db.models_prodfix import ProdfixKillSwitch

logger = logging.getLogger("ido.prodfix.killswitch")

GLOBAL = "global"


@dataclass(frozen=True)
class SwitchState:
    engaged: bool
    detail: str


def kill_switch_state(session: Session, settings: Settings, repository: str) -> SwitchState:
    """Engaged if the env hard-off, the global row or the repository row says so."""
    if settings.prodfix_kill_switch:
        return SwitchState(
            True, "auto-merge is disabled by the kill switch (IDO_PRODFIX_KILL_SWITCH)"
        )
    try:
        rows = list(
            session.scalars(
                select(ProdfixKillSwitch).where(
                    ProdfixKillSwitch.scope.in_([GLOBAL, repository.lower()])
                )
            )
        )
    except Exception:  # noqa: BLE001 - unknown state never merges
        logger.exception("kill switch unreadable: treating it as engaged")
        session.rollback()
        return SwitchState(True, "the kill switch could not be read (fail closed)")
    for row in sorted(rows, key=lambda r: r.scope != GLOBAL):
        if row.engaged:
            where = "globally" if row.scope == GLOBAL else f"for {row.scope}"
            why = f": {row.reason}" if row.reason else ""
            return SwitchState(True, f"auto-merge is disabled {where} (kill switch){why}"[:300])
    return SwitchState(False, "off")


def set_kill_switch(
    session: Session,
    *,
    engaged: bool,
    actor: str,
    repository: str | None = None,
    reason: str = "",
) -> ProdfixKillSwitch:
    scope = repository.lower() if repository else GLOBAL
    row = session.get(ProdfixKillSwitch, scope)
    if row is None:
        row = ProdfixKillSwitch(scope=scope)
        session.add(row)
    row.engaged = engaged
    row.reason = reason[:300]
    row.updated_by = actor[:200]
    session.flush()
    audit(
        session,
        actor=actor,
        action="prodfix_kill_switch_" + ("on" if engaged else "off"),
        entity_type="prodfix_kill_switch",
        entity_id=scope,
        payload={"scope": scope, "engaged": engaged, "reason": row.reason},
    )
    return row


def list_switches(session: Session) -> list[ProdfixKillSwitch]:
    return list(session.scalars(select(ProdfixKillSwitch).order_by(ProdfixKillSwitch.scope)))

"""Repo-config filters applied to gate-passed findings (`.ido.yml`).

`skip_categories`: a team that does not want, say, style or test-gap comments
turns those categories off. Matching findings (LLM or static) are stored, not
posted, with a visible `repo_category_off` gate check, never silently dropped.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from ido.repo_config import RepoConfig
from ido.verify.gate import GatedFinding


def apply_category_filter(
    session: Session,
    *,
    cfg: RepoConfig,
    job_id: uuid.UUID,
    findings: list[GatedFinding],
    actor: str = "ido-worker",
) -> int:
    """Reject gate-passed findings whose category is off in `.ido.yml`.
    Returns how many were filtered (one audit event when any)."""
    if not cfg.skip_categories:
        return 0
    from ido.audit.service import audit
    from ido.db.models import CheckResult
    from ido.verify.gate import CheckRecord

    filtered: dict[str, int] = {}
    for g in findings:
        if not g.passed or cfg.category_allowed(g.draft.category):
            continue
        cat = (
            g.draft.category.value if hasattr(g.draft.category, "value") else str(g.draft.category)
        )
        g.gate_status = "rejected"
        g.rejection_reason = f"category {cat} is turned off in .ido.yml"
        g.checks.append(CheckRecord("repo_category_off", CheckResult.fail, {"category": cat}))
        filtered[cat] = filtered.get(cat, 0) + 1
    if filtered:
        audit(
            session,
            actor=actor,
            action="repo_categories_filtered",
            entity_type="review_job",
            entity_id=job_id,
            job_id=job_id,
            payload={"filtered": filtered, "skip_categories": cfg.skip_categories},
        )
        session.commit()
    return sum(filtered.values())


def categories_off_note(cfg: RepoConfig) -> str:
    if not cfg.skip_categories:
        return ""
    return "Turned off for this repository in `.ido.yml`: " + ", ".join(cfg.skip_categories) + "."

"""Learnings v0 (plan Phase 6): remember dismissed findings, suppress repeats.

Record: when the G2 verifier REJECTS a finding (or the judge drops it — v0
records verifier rejections only), we store a learning for the repo: file
path, coarse line bucket, and a normalized title fingerprint.

Suppress: before posting, a new candidate that matches a learning (same
file, word-overlap >= 0.6, within ±8 lines) is rejected with its own
gate-check row — suppression is visible and auditable, never silent.

This is intentionally a soft, per-repo, title-shaped rule: it kills the
"same false positive on every PR" failure mode without pretending to be a
general memory system.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.db.models import Learning
from ido.verify.gate import GatedFinding

_WORD_RE = re.compile(r"[a-z0-9]{3,}")
LINE_BUCKET = 10
LINE_SLACK = 8
OVERLAP_THRESHOLD = 0.6


def fingerprint(title: str) -> str:
    words = sorted(set(_WORD_RE.findall(title.lower())))
    return " ".join(words)


def _similarity(a: str, b: str) -> float:
    wa, wb = set(a.split()), set(b.split())
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)


@dataclass
class Suppression:
    learning_id: int
    similarity: float


def record_rejection(
    session: Session,
    *,
    repository_id: int,
    g: GatedFinding,
    source_ref: str,
) -> Learning | None:
    """Persist a verifier-rejected finding as a learning (idempotent-ish:
    exact duplicates at the same bucket are skipped)."""
    fp = fingerprint(g.draft.title)
    bucket = g.draft.line_start // LINE_BUCKET
    existing = session.scalar(
        select(Learning).where(
            Learning.repository_id == repository_id,
            Learning.file_path == g.draft.file_path,
            Learning.fingerprint == fp,
            Learning.line_bucket == bucket,
        )
    )
    if existing is not None:
        return existing
    learning = Learning(
        repository_id=repository_id,
        file_path=g.draft.file_path,
        line_bucket=bucket,
        fingerprint=fp,
        source="verifier",
        source_ref=source_ref,
    )
    session.add(learning)
    session.flush()
    return learning


def find_suppression(
    session: Session, *, repository_id: int, g: GatedFinding
) -> Suppression | None:
    """Match a candidate against this repo's learnings."""
    fp = fingerprint(g.draft.title)
    candidates = session.scalars(
        select(Learning).where(
            Learning.repository_id == repository_id,
            Learning.file_path == g.draft.file_path,
        )
    ).all()
    best: Suppression | None = None
    for learning in candidates:
        if abs(learning.line_bucket * LINE_BUCKET - g.draft.line_start) > LINE_SLACK:
            continue
        sim = _similarity(learning.fingerprint, fp)
        if sim >= OVERLAP_THRESHOLD and (best is None or sim > best.similarity):
            best = Suppression(learning_id=learning.id, similarity=round(sim, 3))
    return best


def apply_suppressions(
    session: Session,
    *,
    repository_id: int,
    job_id: uuid.UUID,
    findings: list[GatedFinding],
    actor: str = "ido-worker",
) -> int:
    """Learnings v0 in both pipelines: reject candidates that repeat a claim
    this repo already rejected (verifier) or a human dismissed / marked false
    positive. Each suppressed finding gets a `learnings` gate check; one
    `learnings_suppressed` audit event counts them. Returns the count."""
    from ido.audit.service import audit
    from ido.db.models import CheckResult
    from ido.verify.gate import CheckRecord

    suppressed = 0
    for g in findings:
        if not g.passed:
            continue
        hit = find_suppression(session, repository_id=repository_id, g=g)
        if hit is None:
            continue
        g.gate_status = "rejected"
        g.rejection_reason = (
            f"learned suppression (similarity {hit.similarity:.2f} "
            f"to dismissed finding, learning #{hit.learning_id})"
        )
        g.checks.append(
            CheckRecord(
                "learnings",
                CheckResult.fail,
                {"learning_id": hit.learning_id, "similarity": hit.similarity},
            )
        )
        suppressed += 1
    if suppressed:
        audit(
            session,
            actor=actor,
            action="learnings_suppressed",
            entity_type="review_job",
            entity_id=job_id,
            job_id=job_id,
            payload={"suppressed": suppressed},
        )
        session.commit()
    return suppressed

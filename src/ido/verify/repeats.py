"""No repeat comments across pushes.

Every push to a pull request starts a new review of the whole diff. Without
this step a bug Ido already flagged on commit 1 is flagged again, as a new
inline comment, on commit 2, 3, 4 ... until someone fixes it: the
"same comment on every push" noise that makes developers mute a reviewer.

Rule: before the verifier (so a repeat costs no G2 or judge tokens), a
candidate that matches a finding **already posted inline on an earlier commit
of the same PR and still OPEN** is not posted again. It is stored with a
`repeat_of_open` gate check and the reason, and the PR summary lists the
earlier findings that are still open, so nothing is hidden.

A match needs ALL of: the same file, the same category, a near-identical
title (word overlap >= 0.75), a shared evidence quote (one changed line of
code, at least MIN_QUOTE characters) and anchors within +-LINE_SLACK lines.
Matching is one-to-one: an earlier finding absorbs at most one candidate.
When in doubt Ido posts: a missed bug is worse than a repeated comment.

Not suppressed: anything resolved, dismissed or marked false positive (a
dismissal is handled by learnings; a "resolved" finding that comes back means
the fix did not hold, so it is posted again), and findings from earlier
reviews that were stored but never posted.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.verify.gate import GatedFinding
from ido.verify.learnings import _similarity, fingerprint

logger = logging.getLogger("ido.repeats")

# Anchors may move between pushes when code is added above them. 20 lines is
# a deliberate trade-off: a claim that moved further is posted again (a
# repeated comment), never silently hidden.
LINE_SLACK = 20
TITLE_THRESHOLD = 0.75  # word overlap; "get_user" vs "get_order" titles stay apart
MIN_QUOTE = 12
MAX_PREVIOUS = 500  # bound the scan on a PR with a very long history


@dataclass(frozen=True)
class EarlierFinding:
    finding_id: int
    external_key: str
    file_path: str
    line_start: int
    category: str
    title: str
    fingerprint: str
    quotes: frozenset[str]
    anchor_sha: str = ""  # the commit its line number belongs to


@dataclass(frozen=True)
class Repeat:
    """A candidate that repeats an earlier, still-open posted finding."""

    candidate_key: str
    earlier: EarlierFinding
    how: str  # what matched (recorded in the gate check)


def _norm_quote(text: str) -> str:
    return " ".join(str(text).split())


def _quotes(evidence: object) -> frozenset[str]:
    raw: list = []
    if isinstance(evidence, dict):
        raw = evidence.get("quotes") or []
    elif isinstance(evidence, list):
        raw = evidence
    out = set()
    for q in raw:
        n = _norm_quote(q)
        if len(n) >= MIN_QUOTE:
            out.add(n)
    return frozenset(out)


def open_posted_findings(
    session: Session, *, pull_request_id: int, exclude_commit: str = ""
) -> list[EarlierFinding]:
    """Findings Ido posted inline on earlier reviews of this PR that nobody
    has resolved, dismissed or marked false positive yet."""
    from ido.db.models import Finding, Review, ReviewStatus
    from ido.db.models_human import FindingState, FindingStatus

    stmt = (
        select(Finding, FindingState.status)
        .join(Review, Finding.review_id == Review.id)
        .outerjoin(FindingState, FindingState.finding_id == Finding.id)
        .where(
            Review.pull_request_id == pull_request_id,
            Review.status == ReviewStatus.posted.value,
            Finding.comment_id.is_not(None),
        )
        .order_by(Finding.id.desc())
        .limit(MAX_PREVIOUS)
    )
    if exclude_commit:
        stmt = stmt.where(Review.commit_sha != exclude_commit)
    out: list[EarlierFinding] = []
    for finding, status in session.execute(stmt).all():
        if status is not None and status != FindingStatus.open.value:
            continue
        out.append(
            EarlierFinding(
                finding_id=finding.id,
                external_key=finding.external_key,
                file_path=finding.file_path,
                line_start=int(finding.line_start),
                category=finding.category,
                title=finding.title,
                fingerprint=fingerprint(finding.title),
                quotes=_quotes(finding.evidence),
                anchor_sha=finding.anchor_sha or "",
            )
        )
    return out


def _category(g: GatedFinding) -> str:
    cat = g.draft.category
    return cat.value if hasattr(cat, "value") else str(cat)


def _score(g: GatedFinding, e: EarlierFinding) -> tuple[float, int] | None:
    """(title similarity, line distance) when `g` repeats `e`, else None.

    Every condition must hold (when in doubt, post: a missed bug is worse than
    a repeated comment): same file, same category, a near-identical title, a
    shared evidence quote, and anchors within LINE_SLACK lines."""
    if e.file_path != g.draft.file_path or e.category != _category(g):
        return None
    distance = abs(e.line_start - g.draft.line_start)
    if distance > LINE_SLACK:
        return None
    sim = _similarity(e.fingerprint, fingerprint(g.draft.title))
    if sim < TITLE_THRESHOLD:
        return None
    quotes = _quotes(list(g.draft.evidence or []))
    if not (quotes and e.quotes and (quotes & e.quotes)):
        return None
    return sim, distance


def match_earlier(g: GatedFinding, earlier: list[EarlierFinding]) -> Repeat | None:
    """The best earlier finding this one candidate repeats, or None."""
    hits = match_all([g], earlier)
    return hits[0] if hits else None


def match_all(candidates: list[GatedFinding], earlier: list[EarlierFinding]) -> list[Repeat]:
    """One-to-one matching: each earlier finding absorbs at most ONE candidate
    (the closest), and each candidate matches at most one earlier finding.
    A second candidate that resembles the same earlier finding is a different
    bug until proven otherwise, so it is posted."""
    pairs: list[tuple[float, int, int, int]] = []
    for ci, g in enumerate(candidates):
        for ei, e in enumerate(earlier):
            sc = _score(g, e)
            if sc is not None:
                pairs.append((-sc[0], sc[1], ci, ei))
    pairs.sort()
    used_c: set[int] = set()
    used_e: set[int] = set()
    out: list[Repeat] = []
    for _neg_sim, _dist, ci, ei in pairs:
        if ci in used_c or ei in used_e:
            continue
        used_c.add(ci)
        used_e.add(ei)
        out.append(
            Repeat(
                candidate_key=candidates[ci].external_key, earlier=earlier[ei], how="title+evidence"
            )
        )
    return out


def apply_repeat_suppression(
    session: Session,
    *,
    pull_request_id: int,
    head_sha: str,
    job_id: uuid.UUID,
    findings: list[GatedFinding],
    actor: str = "ido-worker",
    remap: Callable[[EarlierFinding], EarlierFinding] | None = None,
) -> list[Repeat]:
    """Mark candidates that repeat an earlier open finding as not postable
    (gate check `repeat_of_open`, audited). Returns the repeats, for the
    summary. Never raises into the pipeline: a failure here posts as before.

    `remap` (incremental re-review) moves an earlier finding's line to the
    current head before matching, so code added above it does not push it
    out of LINE_SLACK."""
    from ido.audit.service import audit
    from ido.db.models import CheckResult
    from ido.verify.gate import CheckRecord

    candidates = [g for g in findings if g.passed]
    if not candidates:
        return []
    try:
        # a savepoint: a failed read rolls back only itself, never the review's
        # pending work (on Postgres a failed statement would poison the transaction)
        with session.begin_nested():
            earlier = open_posted_findings(
                session, pull_request_id=pull_request_id, exclude_commit=head_sha
            )
    except Exception:  # noqa: BLE001 - a lookup failure must not stop the review
        logger.exception("repeat lookup failed; posting without repeat suppression")
        return []
    if not earlier:
        return []
    if remap is not None:
        earlier = [remap(e) for e in earlier]
    by_key = {g.external_key: g for g in candidates}
    repeats = match_all(candidates, earlier)
    for hit in repeats:
        g = by_key[hit.candidate_key]
        g.gate_status = "rejected"
        g.rejection_reason = (
            f"already posted on an earlier commit as {hit.earlier.external_key} (still open)"
        )
        g.checks.append(
            CheckRecord(
                "repeat_of_open",
                CheckResult.fail,
                {
                    "earlier_finding_id": hit.earlier.finding_id,
                    "earlier_key": hit.earlier.external_key,
                    "matched_by": hit.how,
                },
            )
        )
    if repeats:
        audit(
            session,
            actor=actor,
            action="repeats_suppressed",
            entity_type="review_job",
            entity_id=job_id,
            job_id=job_id,
            payload={
                "suppressed": len(repeats),
                "earlier": sorted({r.earlier.external_key for r in repeats}),
            },
        )
        session.commit()
    return repeats


def still_open_lines(repeats: list[Repeat]) -> list[tuple[str, str, int, str]]:
    """(key, path, line, title) of each earlier finding, once, for the summary."""
    seen: dict[str, tuple[str, str, int, str]] = {}
    for r in repeats:
        e = r.earlier
        seen.setdefault(e.external_key, (e.external_key, e.file_path, e.line_start, e.title))
    return list(seen.values())

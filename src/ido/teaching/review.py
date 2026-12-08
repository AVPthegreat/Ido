"""Teaching mode inside a review: the three hooks both pipelines call.

1. `prepare()` after the PR is fetched: keeps the effective teaching settings
   (and the repository's `batch-*` topic) on the repository row.
2. `annotate()` after the findings are stored: labels each finding with its
   concept (`evidence.teaching.concept`, read by the faculty view) and runs the
   no-full-fix checker over the stored description and suggested fix, so the
   dashboard and the API never show more than the PR comment does.
3. `finish_summary()` on the PR summary: the checker again, plus one line
   saying the review is in teaching mode and which concepts it covered.

Nothing here touches the gate, the verifier or which findings are posted:
teaching mode changes how a finding is written, never whether it is real.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from ido.db.models import CheckResult, Finding, GateCheck
from ido.github.render_guard import guard
from ido.teaching.comments import (
    PROMPT_VERSION,
    flagged_identifiers,
    teaching_summary_note,
    teaching_text,
    withhold_code,
)
from ido.teaching.config import save_snapshot
from ido.teaching.glossary import classify, glossary

if TYPE_CHECKING:
    from ido.repo_config import RepoConfig
    from ido.verify.gate import GatedFinding


def prepare(cfg: RepoConfig, repository: Any, pr_data: dict) -> None:
    base_repo = (pr_data.get("base") or {}).get("repo") or {}
    save_snapshot(repository, cfg.teaching, base_repo.get("topics"))


def prompt_tag(cfg: RepoConfig) -> str:
    return f"+{PROMPT_VERSION}" if cfg.teaching is not None else ""


def annotate(session: Session, cfg: RepoConfig, rows: dict[str, Finding]) -> None:
    if cfg.teaching is None:
        return
    for row in rows.values():
        cid = classify(category=row.category, title=row.title, description=row.description or "")
        removed = 0
        ev0 = row.evidence if isinstance(row.evidence, dict) else {}
        quotes = ev0.get("quotes") if isinstance(ev0.get("quotes"), list) else []
        idents = flagged_identifiers(quotes)
        for attr, limit, strict in (
            ("title", 200, True),
            ("description", 2000, False),
            ("suggested_fix", 2000, True),
        ):
            text, n = teaching_text(
                getattr(row, attr) or "", max_chars=limit, strict=strict, idents=idents
            )
            if n:
                setattr(row, attr, text)
                removed += n
        evidence = dict(row.evidence or {})
        verifier = evidence.get("verifier")
        if isinstance(verifier, dict) and verifier.get("justification"):
            text, n = teaching_text(str(verifier["justification"]), max_chars=1000, idents=idents)
            if n:
                evidence["verifier"] = {**verifier, "justification": text}
                removed += n
        evidence["teaching"] = {
            "concept": cid,
            "level": cfg.teaching.level,
            # the API hides suggested_fix until then (None = never)
            "reveal_fix_after_hours": cfg.teaching.reveal_fix_after_hours,
        }
        row.evidence = evidence
        if removed:
            session.add(
                GateCheck(
                    finding_id=row.id,
                    check_name="teaching_code_withheld",
                    result=CheckResult.warn.value,
                    detail={"blocks": removed},
                )
            )


def model_text(cfg: RepoConfig, text: str) -> str:
    """A model-written summary, filtered for students in teaching mode."""
    if cfg.teaching is None:
        return text
    return teaching_text(text, max_chars=1000)[0]


def finish_summary(cfg: RepoConfig, summary: str, posted: list[GatedFinding]) -> str:
    if cfg.teaching is None:
        return summary
    g = glossary()
    names = []
    for item in posted:
        d = item.draft
        category = d.category.value if hasattr(d.category, "value") else str(d.category)
        concept = g.get(classify(category=category, title=d.title, description=d.description))
        if concept is not None:
            names.append(concept.title)
    checked = withhold_code(summary).text
    body = f"{checked}\n\n*{teaching_summary_note(cfg.teaching, names)}*"
    # the summary's own blob links (trusted by format_summary's guard) stay
    # trusted; a plain str concatenation would drop them (render_guard.Guarded)
    links: frozenset[str] = getattr(summary, "trusted_links", frozenset())
    return guard(body, links, where="teaching_summary")


def visible_suggested_fix(finding: Finding) -> str:
    """What the API may return as a finding's suggested fix: in teaching mode
    nothing until the reveal window has passed (never with `never`)."""
    from datetime import UTC, datetime, timedelta

    ev = finding.evidence if isinstance(finding.evidence, dict) else {}
    teach = ev.get("teaching")
    if not isinstance(teach, dict):
        return finding.suggested_fix or ""
    hours = teach.get("reveal_fix_after_hours")
    created = finding.created_at
    if not isinstance(hours, int | float) or created is None:
        return ""
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)
    if datetime.now(UTC) - created < timedelta(hours=float(hours)):
        return ""
    return finding.suggested_fix or ""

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
from ido.teaching.comments import PROMPT_VERSION, teaching_summary_note, withhold_code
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
        for attr in ("description", "suggested_fix"):
            result = withhold_code(getattr(row, attr) or "")
            if result.removed_blocks:
                setattr(row, attr, result.text)
                removed += result.removed_blocks
        row.evidence = {
            **(row.evidence or {}),
            "teaching": {"concept": cid, "level": cfg.teaching.level},
        }
        if removed:
            session.add(
                GateCheck(
                    finding_id=row.id,
                    check_name="teaching_code_withheld",
                    result=CheckResult.warn.value,
                    detail={"blocks": removed},
                )
            )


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
    return f"{checked}\n\n*{teaching_summary_note(cfg.teaching, names)}*"

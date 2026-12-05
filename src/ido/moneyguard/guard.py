"""Money and data-loss guard: run the rules on a PR and grade its risk.

`run_moneyguard(files, fetch)` is what the static stage calls. It returns the
guard's findings as ordinary `StaticFinding`s (tool "moneyguard"), so they go
through the same diff placement, fusion, gate records, storage and inline
posting as Semgrep's, plus a per-PR `MoneyRisk` (none / low / high) for the
summary comment.

Risk levels:
  high  at least one high or critical money/data finding on the changed lines
  low   medium findings only, or the PR touches money or migration code and
        the rules found nothing (the model pass still looks at it)
  none  nothing money- or schema-related changed
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from ido.db.models import FindingSeverity
from ido.review.diffmodel import FileDiff
from ido.static_analysis.analyzer import place_in_diff
from ido.static_analysis.models import StaticFinding, ToolRun

from .rules import Hit, RuleSet, load_rules, scan_text

TOOL = "moneyguard"
RiskLevel = Literal["none", "low", "high"]

# a changed line or path that makes the PR "money relevant" (risk low, and the
# focused model pass runs) even when no rule fires
_MONEY_WORDS = re.compile(
    r"razorpay|stripe|paypal|payment|refund|payout|invoice|billing|checkout|wallet|"
    r"\bcharge|\bbalance\b|\bcredits?\b|currency|\bprice\b|amount|paise|\bcents\b|subscription|ledger",
    re.I,
)
_HIGH = {FindingSeverity.critical, FindingSeverity.high}


@dataclass
class MoneyRisk:
    level: RiskLevel = "none"
    high: int = 0
    other: int = 0
    reasons: list[str] = field(default_factory=list)  # rule titles, most severe first
    relevant_files: list[str] = field(default_factory=list)
    model_findings: int = 0  # posted findings of the "money" specialist (multi only)

    def escalate_with_model(self, high: int, other: int) -> MoneyRisk:
        """Fold the money specialist's posted findings into the level."""
        level: RiskLevel = self.level
        if high:
            level = "high"
        elif other and level == "none":
            level = "low"
        return MoneyRisk(
            level=level,
            high=self.high,
            other=self.other,
            reasons=list(self.reasons),
            relevant_files=list(self.relevant_files),
            model_findings=high + other,
        )

    def line(self) -> str:
        """The summary line, e.g. '**Money/data risk: HIGH** · 2 finding(s): ...'."""
        head = f"**Money/data risk: {self.level.upper()}**"
        n = self.high + self.other
        if n:
            shown = "; ".join(self.reasons[:3])
            more = f" (+{len(self.reasons) - 3} more)" if len(self.reasons) > 3 else ""
            head += f" · {n} money/data finding(s) on changed lines: {shown}{more}."
        elif self.level == "low":
            head += " · money or schema code changed; no rule fired."
        else:
            head += " · no payment, money or migration code changed."
        if self.model_findings:
            head += f" The money reviewer added {self.model_findings} finding(s)."
        return head

    def to_dict(self) -> dict:
        return {
            "level": self.level,
            "high": self.high,
            "other": self.other,
            "reasons": self.reasons,
            "relevant_files": self.relevant_files[:20],
            "model_findings": self.model_findings,
        }


@dataclass
class MoneyGuardResult:
    run: ToolRun
    findings: list[StaticFinding]
    risk: MoneyRisk

    @property
    def relevant(self) -> bool:
        return self.risk.level != "none"


def new_side_text(fdiff: FileDiff) -> str:
    """Best-effort head text from the patch alone (unknown lines are blank).

    Used when the head file cannot be fetched: line numbers stay exact, the
    whole-file conditions only see the hunks.
    """
    numbered: dict[int, str] = {}
    for hunk in fdiff.hunks:
        n = hunk.new_start
        for raw in _hunk_body(fdiff.raw, hunk.header):
            if raw.startswith("-") or raw.startswith("\\"):
                continue
            numbered[n] = raw[1:] if raw[:1] in ("+", " ") else raw
            n += 1
    if not numbered:
        return ""
    return "\n".join(numbered.get(i, "") for i in range(1, max(numbered) + 1))


def _hunk_body(patch: str, header: str) -> list[str]:
    lines = patch.splitlines()
    try:
        start = lines.index(header) + 1
    except ValueError:
        return []
    body: list[str] = []
    for raw in lines[start:]:
        if raw.startswith("@@"):
            break
        body.append(raw)
    return body


def _to_finding(path: str, hit: Hit, version: str) -> StaticFinding:
    r = hit.rule
    return StaticFinding(
        tool=TOOL,
        tool_version=version,
        rule_id=r.id,
        title=r.title,
        message=f"{r.message}\n\nFix: {r.fix}",
        severity=r.severity,
        category=r.category,
        file_path=path,
        line_start=hit.line,
        line_end=hit.end_line,
        cwe=list(r.cwe),
        confidence=r.confidence,
        evidence=[hit.snippet] if hit.snippet else [],
    )


def grade(findings: list[StaticFinding], relevant_files: list[str]) -> MoneyRisk:
    reportable = [f for f in findings if f.reportable]
    reportable.sort(key=lambda f: (0 if f.severity in _HIGH else 1, f.file_path, f.line_start))
    high = sum(1 for f in reportable if f.severity in _HIGH)
    other = len(reportable) - high
    reasons: list[str] = []
    for f in reportable:
        label = f"{f.title} (`{f.file_path}:{f.line_start}`)"
        if label not in reasons:
            reasons.append(label)
    level: RiskLevel = "high" if high else ("low" if other or relevant_files else "none")
    return MoneyRisk(
        level=level, high=high, other=other, reasons=reasons, relevant_files=relevant_files
    )


def is_money_relevant(fdiff: FileDiff, ruleset: RuleSet) -> bool:
    if ruleset.migration_paths.search(fdiff.new_path) or fdiff.new_path.endswith(".prisma"):
        return True
    if _MONEY_WORDS.search(fdiff.new_path):
        return True
    return any(_MONEY_WORDS.search(text) for _, text in fdiff.changed_texts)


def run_moneyguard(
    files: list[FileDiff],
    fetch: Callable[[str], str] | None = None,
    *,
    ruleset: RuleSet | None = None,
) -> MoneyGuardResult:
    """Run every money rule on the changed lines of the PR's files."""
    started = time.monotonic()
    rs = ruleset or load_rules()
    raw: list[StaticFinding] = []
    relevant: list[str] = []
    for fdiff in files:
        if fdiff.status == "removed" or not fdiff.hunks:
            continue
        if is_money_relevant(fdiff, rs):
            relevant.append(fdiff.new_path)
        if not any(r.applies_to(fdiff.new_path) for r in rs.rules):
            continue
        text = ""
        if fetch is not None:
            try:
                text = fetch(fdiff.new_path)
            except Exception:  # noqa: BLE001 - a missing head file falls back to the patch
                text = ""
        if not text:
            text = new_side_text(fdiff)
        hits = scan_text(fdiff.new_path, text, fdiff.all_changed_new_lines(), rs)
        raw += [_to_finding(fdiff.new_path, h, rs.version) for h in hits]
    placed = place_in_diff(raw, files)
    run = ToolRun(
        tool=TOOL,
        status="ok",
        version=rs.version,
        duration_s=time.monotonic() - started,
        raw_findings=len(raw),
    )
    return MoneyGuardResult(run=run, findings=placed, risk=grade(placed, relevant))

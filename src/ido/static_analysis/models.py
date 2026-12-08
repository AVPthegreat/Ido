"""Normalised static-analysis results (spec TRD: StaticAnalyzer, static_findings).

Every tool's raw output (Semgrep JSON, CodeQL SARIF) is turned into
`StaticFinding` objects with one shape: rule id, severity, CWE, file/line,
message, tool + tool version, and evidence (a dataflow path summary for
CodeQL). `ToolRun` records how each tool run went, so a failed or slow tool
is visible in the audit trail instead of failing the review.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from ido.db.models import FindingCategory, FindingSeverity

if TYPE_CHECKING:
    from ido.moneyguard.guard import MoneyRisk

_SEVERITY_RANK = {
    FindingSeverity.critical: 0,
    FindingSeverity.high: 1,
    FindingSeverity.medium: 2,
    FindingSeverity.low: 3,
}

_CWE_RE = re.compile(r"cwe[-_ ]?0*(\d+)", re.IGNORECASE)

TOOL_LABELS = {"semgrep": "Semgrep", "codeql": "CodeQL", "moneyguard": "Ido money guard"}


def normalise_cwe(raw: str) -> str | None:
    """'CWE-89: Improper ...' / 'external/cwe/cwe-089' -> 'CWE-89'."""
    m = _CWE_RE.search(raw)
    return f"CWE-{int(m.group(1))}" if m else None


def severity_rank(sev: FindingSeverity) -> int:
    return _SEVERITY_RANK.get(sev, 9)


@dataclass
class StaticFinding:
    tool: str  # semgrep | codeql | moneyguard
    tool_version: str
    rule_id: str
    title: str
    message: str
    severity: FindingSeverity
    category: FindingCategory
    file_path: str
    line_start: int
    line_end: int
    cwe: list[str] = field(default_factory=list)
    owasp: str = ""
    confidence: str = "MEDIUM"  # rule author's confidence: HIGH | MEDIUM | LOW
    # dataflow path summary (CodeQL) or the matched line (Semgrep, non-secret)
    evidence: list[str] = field(default_factory=list)
    # new-side lines of every dataflow step (CodeQL); empty for Semgrep
    flow_lines: list[int] = field(default_factory=list)
    secret: bool = False  # hardcoded-secret rule: never store/echo the match
    # Diff placement, filled by the analyzer against the PR's hunks
    in_hunk: bool = False  # range sits inside one changed hunk (can be anchored)
    on_changed_line: bool = False  # the reported range touches a '+' line
    flow_touches_change: bool = False  # some dataflow step is on a '+' line

    @property
    def reportable(self) -> bool:
        """Postable inline: anchored in a hunk and caused by this PR's lines."""
        return self.in_hunk and (self.on_changed_line or self.flow_touches_change)

    @property
    def needs_verifier(self) -> bool:
        """A money-guard finding of a rule below HIGH confidence (name-based
        heuristics such as float money or read-modify-write): a candidate for
        the G2 verifier, never posted as an authoritative static finding."""
        return self.tool == "moneyguard" and self.confidence != "HIGH"

    @property
    def authoritative(self) -> bool:
        """Reportable and trusted: posted without the verifier (fusion)."""
        return self.reportable and not self.needs_verifier

    @property
    def fingerprint(self) -> str:
        raw = f"{self.tool}|{self.rule_id}|{self.file_path}|{self.line_start}"
        return hashlib.sha256(raw.encode()).hexdigest()[:16]

    def to_dict(self) -> dict:
        return {
            "tool": self.tool,
            "tool_version": self.tool_version,
            "rule_id": self.rule_id,
            "title": self.title,
            "severity": self.severity.value,
            "category": self.category.value,
            "cwe": self.cwe,
            "file_path": self.file_path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "in_hunk": self.in_hunk,
            "on_changed_line": self.on_changed_line,
            "flow_touches_change": self.flow_touches_change,
        }


@dataclass
class ToolRun:
    tool: str
    status: str  # ok | failed | timeout | unavailable | skipped
    version: str = ""
    pinned_version: str = ""
    duration_s: float = 0.0
    error: str = ""  # short, operator-facing; never a stack trace or file content
    raw_findings: int = 0  # before diff filtering
    languages: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def to_dict(self) -> dict:
        out: dict = {
            "tool": self.tool,
            "status": self.status,
            "version": self.version,
            "duration_s": round(self.duration_s, 2),
            "raw_findings": self.raw_findings,
        }
        if self.pinned_version and self.version and self.version != self.pinned_version:
            out["version_mismatch"] = {"pinned": self.pinned_version, "found": self.version}
        if self.languages:
            out["languages"] = self.languages
        if self.error:
            out["error"] = self.error
        return out


@dataclass
class StaticReport:
    runs: list[ToolRun] = field(default_factory=list)
    # findings inside files the PR touched (both reportable and not)
    findings: list[StaticFinding] = field(default_factory=list)
    files_scanned: int = 0
    # money and data-loss guard (ido.moneyguard): None when the guard is off
    money_risk: MoneyRisk | None = None

    def money_line(
        self, model_high: int = 0, model_other: int = 0, *, verifier: bool = True
    ) -> str:
        """The bold "Money/data risk" summary line ('' when the guard is off).

        `model_high` / `model_other`: posted money findings that went through
        the verifier (the money specialist's, and guard candidates the
        verifier confirmed), which can raise the level the line rules gave.
        `verifier=False` (single pipeline): guard candidates were not posted.
        """
        if self.money_risk is None:
            return ""
        risk = self.money_risk
        if model_high or model_other:
            risk = risk.escalate_with_model(model_high, model_other)
        return risk.line(verifier=verifier)

    @property
    def reportable(self) -> list[StaticFinding]:
        return [f for f in self.findings if f.reportable]

    @property
    def touched_only(self) -> list[StaticFinding]:
        """In a touched file but not caused by changed lines: flagged, not posted."""
        return [f for f in self.findings if not f.reportable]

    @property
    def failed(self) -> list[ToolRun]:
        return [r for r in self.runs if r.status in ("failed", "timeout", "unavailable")]

    def versions(self) -> dict[str, str]:
        return {r.tool: r.version for r in self.runs if r.version}

    def summary_line(self) -> str:
        """One plain line for the PR summary comment."""
        if not self.runs:
            return ""
        parts = []
        for r in self.runs:
            label = TOOL_LABELS.get(r.tool, r.tool)
            if r.status == "ok":
                parts.append(f"{label} {r.version}".strip())
            elif r.status == "skipped":
                continue
            else:
                parts.append(f"{label} could not complete ({r.status})")
        if not parts:
            return ""
        line = "Static analysis: " + "; ".join(parts) + "."
        n_rep, n_touch = len(self.reportable), len(self.touched_only)
        if any(r.ok for r in self.runs):
            line += f" {n_rep} finding(s) on changed lines"
            if n_touch:
                line += f", {n_touch} more in touched files outside the change (stored, not posted)"
            line += "."
        if self.failed:
            line += " The review continued without the failed tool."
        return line

    def to_audit(self) -> dict:
        return {
            "runs": [r.to_dict() for r in self.runs],
            "files_scanned": self.files_scanned,
            "reportable": len(self.reportable),
            "touched_only": len(self.touched_only),
            "rules": sorted({f.rule_id for f in self.reportable}),
            **({"money_risk": self.money_risk.to_dict()} if self.money_risk else {}),
        }

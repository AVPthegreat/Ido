"""G3 static corroboration (plan Section 9, Phase 6): scoped, evidence-only.

A tiny built-in regex signal scanner runs over the
changed lines near a finding. A matching signal NEVER confirms a finding —
it adds evidence: recorded in gate_checks, shown in the posted comment as
"corroborated by static scan". Unconfirmed findings still go through the
normal verdict path.

Deliberately v0: regex signals over changed lines only (never whole files),
bounded to the finding's ±2-line neighborhood, so cost is ~zero and false
positives stay local. The real static layer (Semgrep + CodeQL, authoritative
findings and static/LLM fusion) is `ido.static_analysis`; these signals stay
as a zero-cost corroboration hint for LLM findings in the multi pipeline.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ido.review.diffmodel import FileDiff
from ido.verify.gate import GatedFinding

# (signal name, pattern over a single changed line's content)
SIGNALS: list[tuple[str, re.Pattern[str]]] = [
    # SQL text built from data inside execute(...): an f-string with a {field},
    # "..." + value, "..." % value or "...".format(...). A %s/? placeholder
    # with a separate params tuple is the SAFE form and must not match.
    (
        "sql-concat",
        re.compile(
            r"execute\(\s*(?:"
            r"[fF][rR]?(['\"]).*?\{[^}]+\}.*?\1"  # f"... {x} ..."
            r"|(['\"]).*?\2\s*(?:\+|%\s*[\w(]|\.format\()"  # "..." + x / % x / .format(
            r"|[\w.]+\s*\+\s*['\"]"  # base + "..."
            r")",
            re.IGNORECASE,
        ),
    ),
    (
        "hardcoded-secret",
        re.compile(r"(sk-[a-z0-9-]{20,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY)"),
    ),
    ("shell-true", re.compile(r"shell\s*=\s*True")),
    ("eval-exec", re.compile(r"\b(eval|exec)\s*\(")),
    ("except-pass", re.compile(r"except\s*[^:]*:\s*pass\b")),
    ("mutable-default", re.compile(r"def\s+\w+\([^)]*=\s*(\[\]|\{\})")),
    ("assert-guard", re.compile(r"^\s*assert\s+.+(?:auth|admin|permission|role)", re.IGNORECASE)),
    ("yaml-unsafe-load", re.compile(r"yaml\.load\((?!.*Loader)")),
]


@dataclass
class Corroboration:
    signals: list[str]  # matched signal names
    lines: list[int]  # changed lines that matched


def _changed_texts_near(fdiff: FileDiff, line_start: int, slack: int = 2) -> list[tuple[int, str]]:
    lo, hi = line_start - slack, line_start + slack
    return [(n, t) for n, t in fdiff.changed_texts if lo <= n <= hi]


def corroborate(findings: list[GatedFinding], files: list[FileDiff]) -> dict[str, Corroboration]:
    """Match static signals near each finding's anchor. Evidence only."""
    by_path = {f.new_path: f for f in files}
    out: dict[str, Corroboration] = {}
    for g in findings:
        fdiff = by_path.get(g.draft.file_path)
        if fdiff is None:
            continue
        signals: list[str] = []
        lines: list[int] = []
        for line_no, text in _changed_texts_near(fdiff, g.draft.line_start):
            for name, pattern in SIGNALS:
                if pattern.search(text) and name not in signals:
                    signals.append(name)
                    lines.append(line_no)
        if signals:
            out[g.external_key] = Corroboration(signals=signals, lines=lines)
    return out

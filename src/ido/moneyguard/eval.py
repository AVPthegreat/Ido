"""Eval runner for the money and data-loss guard (eval/datasets/moneyguard).

Each case is one small source file shown to the guard as a PR file (fully
added, or only the `changed` line ranges), plus optional `also` files added in
the same PR (e.g. the migration that created the column the case drops), with
a label:

  positive  every `expect` item (rule id + line) must be found
  negative  clean code: any finding is a false alarm

Reported numbers:
  recall            expected findings found / expected findings
  case_recall       positive cases with every expected finding found
  false_alarm_rate  negative cases with at least one finding / negative cases
  trusted_false_alarm_cases  of those, cases with a finding from a HIGH-confidence
                    rule, which posts without the verifier
  demoted_findings  findings an exception kept at MEDIUM (they go through the
                    verifier; review round 3: exceptions demote, never suppress)
  extra_findings    findings on positive cases that were not expected
  risk_accuracy     cases whose money/data risk level matches the label (the
                    level if the verifier confirmed every candidate finding)

Usage:
  uv run python -m ido.moneyguard.eval [--dataset DIR] [--json OUT]
      [--min-recall 0.9] [--max-false-alarm 0.1]

Static rules only: no model call, no network, no cost. A line within
`LINE_TOLERANCE` of the expected one counts as the same finding.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from ido.moneyguard.guard import run_moneyguard
from ido.review.diffmodel import FileDiff, parse_patch

DEFAULT_DATASET = Path("eval/datasets/moneyguard")
LINE_TOLERANCE = 1


@dataclass
class Expect:
    rule: str
    line: int


@dataclass
class Case:
    id: str
    label: str  # positive | negative
    path: str  # the file path as it appears in the PR
    source: str
    risk: str
    expect: list[Expect] = field(default_factory=list)
    changed: list[tuple[int, int]] | None = None
    note: str = ""
    also: list[tuple[str, str]] = field(default_factory=list)  # (path, source), added


@dataclass
class CaseResult:
    case: Case
    found: list[tuple[str, int]]
    matched: list[Expect]
    missed: list[Expect]
    extra: list[tuple[str, int]]
    risk: str
    trusted: list[tuple[str, int]] = field(default_factory=list)  # skip the verifier
    demoted: int = 0  # findings an exception demoted to the verifier (never hidden)

    @property
    def ok(self) -> bool:
        if self.case.label == "negative":
            return not self.found
        return not self.missed


def _ranges(raw: Any) -> list[tuple[int, int]] | None:
    if raw is None:
        return None
    out: list[tuple[int, int]] = []
    for item in raw:
        text = str(item)
        lo, _, hi = text.partition("-")
        out.append((int(lo), int(hi or lo)))
    return out


def load_cases(dataset: Path) -> list[Case]:
    data = yaml.safe_load((dataset / "cases.yml").read_text(encoding="utf-8"))
    cases: list[Case] = []
    seen: set[str] = set()
    for item in data["cases"]:
        cid = str(item["id"])
        if cid in seen:
            raise ValueError(f"duplicate case id {cid}")
        seen.add(cid)
        label = str(item["label"])
        if label not in ("positive", "negative"):
            raise ValueError(f"{cid}: label must be positive or negative")
        expect = [Expect(rule=str(e["rule"]), line=int(e["line"])) for e in item.get("expect", [])]
        if (label == "positive") != bool(expect):
            raise ValueError(f"{cid}: positives need expect items, negatives none")
        cases.append(
            Case(
                id=cid,
                label=label,
                path=str(item["path"]),
                source=(dataset / str(item["file"])).read_text(encoding="utf-8"),
                risk=str(item.get("risk", "high" if label == "positive" else "low")),
                expect=expect,
                changed=_ranges(item.get("changed")),
                note=str(item.get("note", "")),
                also=[
                    (str(a["path"]), (dataset / str(a["file"])).read_text(encoding="utf-8"))
                    for a in item.get("also") or []
                ],
            )
        )
    return cases


def case_patch(case: Case) -> FileDiff:
    """The case as a one-file PR: the whole file added, or only `changed` lines."""
    lines = case.source.splitlines()
    if case.changed is None:
        body = "\n".join("+" + ln for ln in lines)
        patch = f"--- /dev/null\n+++ b/{case.path}\n@@ -0,0 +1,{len(lines)} @@\n{body}\n"
        return parse_patch(patch, status="added", new_path=case.path)
    changed = {n for lo, hi in case.changed for n in range(lo, hi + 1)}
    body_lines = [("+" if i + 1 in changed else " ") + ln for i, ln in enumerate(lines)]
    old_count = len(lines) - len(changed & set(range(1, len(lines) + 1)))
    patch = (
        f"--- a/{case.path}\n+++ b/{case.path}\n@@ -1,{old_count} +1,{len(lines)} @@\n"
        + "\n".join(body_lines)
        + "\n"
    )
    return parse_patch(patch, status="modified", new_path=case.path)


def _added(path: str, source: str) -> FileDiff:
    lines = source.splitlines()
    body = "\n".join("+" + ln for ln in lines)
    patch = f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}\n"
    return parse_patch(patch, status="added", new_path=path)


def run_case(case: Case) -> CaseResult:
    sources = {path: src for path, src in case.also}
    sources[case.path] = case.source
    files = [_added(path, src) for path, src in case.also] + [case_patch(case)]
    # the case's files are the whole repository (for the same-migration
    # demotion's check that no other migration names the object)
    result = run_moneyguard(
        files,
        lambda path: sources[path],
        list_dir=lambda folder: [p for p in sources if p.rpartition("/")[0] == folder],
    )
    found = [(f.rule_id, f.line_start) for f in result.findings if f.reportable]
    matched: list[Expect] = []
    missed: list[Expect] = []
    used: set[int] = set()
    for exp in case.expect:
        idx = next(
            (
                i
                for i, (rule, line) in enumerate(found)
                if i not in used and rule == exp.rule and abs(line - exp.line) <= LINE_TOLERANCE
            ),
            None,
        )
        if idx is None:
            missed.append(exp)
        else:
            used.add(idx)
            matched.append(exp)
    extra = [f for i, f in enumerate(found) if i not in used]
    trusted = [(f.rule_id, f.line_start) for f in result.findings if f.authoritative]
    return CaseResult(
        case=case,
        found=found,
        matched=matched,
        missed=missed,
        extra=extra,
        risk=result.risk.potential_level,
        trusted=trusted,
        demoted=result.risk.demoted,
    )


def summarize(results: list[CaseResult]) -> dict[str, Any]:
    pos = [r for r in results if r.case.label == "positive"]
    neg = [r for r in results if r.case.label == "negative"]
    expected = sum(len(r.case.expect) for r in pos)
    matched = sum(len(r.matched) for r in pos)
    false_alarms = [r for r in neg if r.found]
    return {
        "cases": len(results),
        "positive_cases": len(pos),
        "negative_cases": len(neg),
        "expected_findings": expected,
        "found_expected": matched,
        "recall": round(matched / expected, 4) if expected else 0.0,
        "case_recall": round(sum(1 for r in pos if r.ok) / len(pos), 4) if pos else 0.0,
        "false_alarm_cases": len(false_alarms),
        "false_alarm_rate": round(len(false_alarms) / len(neg), 4) if neg else 0.0,
        # clean cases with a finding that would post without the verifier
        "trusted_false_alarm_cases": sum(1 for r in neg if r.trusted),
        # findings kept at MEDIUM by an exception (Ted's rule: demote, never suppress)
        "demoted_findings": sum(r.demoted for r in results),
        "extra_findings_on_positives": sum(len(r.extra) for r in pos),
        "risk_accuracy": (
            round(sum(1 for r in results if r.risk == r.case.risk) / len(results), 4)
            if results
            else 0.0
        ),
        "failures": [
            {
                "id": r.case.id,
                "label": r.case.label,
                "missed": [f"{e.rule}@{e.line}" for e in r.missed],
                "false_alarms": (
                    [f"{rule}@{line}" for rule, line in r.found]
                    if r.case.label == "negative"
                    else []
                ),
            }
            for r in results
            if not r.ok
        ],
        "risk_mismatches": [
            {"id": r.case.id, "expected": r.case.risk, "got": r.risk}
            for r in results
            if r.risk != r.case.risk
        ],
    }


def run_dataset(dataset: Path = DEFAULT_DATASET) -> tuple[list[CaseResult], dict[str, Any]]:
    results = [run_case(c) for c in load_cases(dataset)]
    return results, summarize(results)


def render(summary: dict[str, Any]) -> str:
    lines = [
        "Ido money/data guard eval (static rules, no model calls)",
        f"  cases: {summary['cases']} ({summary['positive_cases']} positive, "
        f"{summary['negative_cases']} clean)",
        f"  recall: {summary['recall']:.1%} "
        f"({summary['found_expected']}/{summary['expected_findings']} expected findings)",
        f"  case recall: {summary['case_recall']:.1%}",
        f"  false-alarm rate: {summary['false_alarm_rate']:.1%} "
        f"({summary['false_alarm_cases']}/{summary['negative_cases']} clean cases flagged)",
        f"  of which posted without the verifier (trusted rules): "
        f"{summary['trusted_false_alarm_cases']}/{summary['negative_cases']}",
        f"  demoted to the verifier by an exception (kept, not hidden): "
        f"{summary['demoted_findings']}",
        f"  extra findings on positive cases: {summary['extra_findings_on_positives']}",
        f"  risk level accuracy: {summary['risk_accuracy']:.1%}",
    ]
    for f in summary["failures"]:
        what = ", ".join(f["missed"] + f["false_alarms"])
        lines.append(f"  FAIL {f['id']} ({f['label']}): {what}")
    for m in summary["risk_mismatches"]:
        lines.append(f"  RISK {m['id']}: expected {m['expected']}, got {m['got']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    ap.add_argument("--dataset", type=Path, default=DEFAULT_DATASET)
    ap.add_argument("--json", type=Path, default=None, help="write the summary as JSON")
    ap.add_argument("--min-recall", type=float, default=None)
    ap.add_argument("--max-false-alarm", type=float, default=None)
    args = ap.parse_args(argv)
    _, summary = run_dataset(args.dataset)
    print(render(summary))
    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    failed = False
    if args.min_recall is not None and summary["recall"] < args.min_recall:
        print(f"recall {summary['recall']:.1%} is below {args.min_recall:.1%}", file=sys.stderr)
        failed = True
    if args.max_false_alarm is not None and summary["false_alarm_rate"] > args.max_false_alarm:
        print(
            f"false-alarm rate {summary['false_alarm_rate']:.1%} is above "
            f"{args.max_false_alarm:.1%}",
            file=sys.stderr,
        )
        failed = True
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())

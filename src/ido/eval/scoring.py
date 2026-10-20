"""Scoring for the tiny eval harness (plan Section 13, Level 1).

Metrics are per-bug, not per-PR (the plan is explicit). For each planted bug
we ask: did Ido produce a gate-passed finding that points at it?

Association rule (one-to-one, greedy nearest first):
  a finding matches a bug iff same file_path and
  |finding.line_start - bug.line_start| <= LOCALIZED_LINES (2)

  recall_localized — fraction of bugs caught with a ±2-line anchor
                     (headline metric; a bug "found" 40 lines away is
                     still a wrong comment, so it doesn't count here)
  recall_any       — fraction of bugs caught anywhere in the right file
                     (diagnostic: how far off the anchors are)
  precision        — associated findings / total gate-passed findings
                     (clean cases make this the FP detector: any passed
                     finding on a clean case is a false positive)
"""

from __future__ import annotations

from dataclasses import dataclass, field

LOCALIZED_LINES = 2
ANY_LINE_LINES = 10


@dataclass
class BugHit:
    bug: dict
    finding_key: str | None  # external_key of the matched finding, if any
    line_delta: int | None  # |line_start - bug.line_start| when matched
    localized: bool  # within ±2


@dataclass
class CaseScore:
    case_id: str
    bug_hits: list[BugHit] = field(default_factory=list)
    passed_findings: int = 0
    true_positives: int = 0  # findings associated with some bug
    posted_comments: int = 0
    total_tokens: int = 0
    latency_ms: float = 0.0

    @property
    def bugs_total(self) -> int:
        return len(self.bug_hits)

    @property
    def bugs_caught_localized(self) -> int:
        return sum(1 for h in self.bug_hits if h.localized)

    @property
    def bugs_caught_any(self) -> int:
        return sum(1 for h in self.bug_hits if h.finding_key is not None)

    @property
    def false_positives(self) -> int:
        return self.passed_findings - self.true_positives

    def to_metrics(self) -> dict:
        caught = self.bugs_caught_localized
        caught_any = self.bugs_caught_any
        return {
            "bugs_total": self.bugs_total,
            "bugs_caught_localized": caught,
            "bugs_caught_any": caught_any,
            "recall_localized": caught / self.bugs_total if self.bugs_total else 1.0,
            "recall_any": caught_any / self.bugs_total if self.bugs_total else 1.0,
            "passed_findings": self.passed_findings,
            "true_positives": self.true_positives,
            "false_positives": self.false_positives,
            "precision": (
                self.true_positives / self.passed_findings if self.passed_findings else 1.0
            ),
            "posted_comments": self.posted_comments,
            "total_tokens": self.total_tokens,
            "latency_ms": round(self.latency_ms, 1),
        }


def score_case(
    case_id: str,
    ground_truth: list[dict],
    findings: list[dict],  # gate-passed findings: [{external_key, file_path, line_start, ...}]
    *,
    posted_comments: int = 0,
    total_tokens: int = 0,
    latency_ms: float = 0.0,
) -> CaseScore:
    score = CaseScore(
        case_id=case_id,
        passed_findings=len(findings),
        posted_comments=posted_comments,
        total_tokens=total_tokens,
        latency_ms=latency_ms,
    )
    used: set[str] = set()

    # sort bugs deterministically; each bug takes the nearest free finding
    for bug in sorted(ground_truth, key=lambda b: (b["file_path"], b["line_start"])):
        best: tuple[int, dict] | None = None
        for finding in findings:
            if finding["external_key"] in used:
                continue
            if finding["file_path"] != bug["file_path"]:
                continue
            delta = abs(finding["line_start"] - bug["line_start"])
            if best is None or delta < best[0]:
                best = (delta, finding)
        if best is not None and best[0] <= ANY_LINE_LINES:
            finding = best[1]
            used.add(finding["external_key"])
            score.bug_hits.append(
                BugHit(
                    bug=bug,
                    finding_key=finding["external_key"],
                    line_delta=best[0],
                    localized=best[0] <= LOCALIZED_LINES,
                )
            )
            if best[0] <= LOCALIZED_LINES:
                score.true_positives += 1
        else:
            score.bug_hits.append(
                BugHit(bug=bug, finding_key=None, line_delta=None, localized=False)
            )
    return score


def median(values: list[float]) -> float:
    ordered = sorted(values)
    n = len(ordered)
    if n == 0:
        return 0.0
    mid = n // 2
    if n % 2:
        return float(ordered[mid])
    return (ordered[mid - 1] + ordered[mid]) / 2.0


def aggregate_metrics(all_runs: list[list[dict]]) -> dict:
    """Median across runs of every metric key. all_runs[r][c] = case metrics."""
    keys = sorted({k for run in all_runs for m in run for k in m})
    out: dict[str, float] = {}
    for key in keys:
        values = [m[key] for run in all_runs for m in run if key in m]
        out[key] = round(median([float(v) for v in values]), 4)
    out["cases"] = len(all_runs[0]) if all_runs else 0
    out["runs"] = len(all_runs)
    return out

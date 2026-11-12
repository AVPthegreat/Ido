"""Benchmark metrics, with the definitions the report prints.

Spec (BRD section 9 "Success Metrics", TRD "Evaluation", "ML/GenAI Evaluation"):
  Precision = true-positive findings / total posted PR comments
  Recall    = true-positive findings / total known bugs in the dataset
  F1        = 2PR / (P + R)                                   target >= 0.75
  False positive rate                                         target <= 15%
  Line-grounding accuracy                                     target >= 98%
  plus review latency and cost per reviewed PR.

Matching (one-to-one, nearest first): a posted finding matches a known bug
when it is in the same file and its line range comes within +-2 lines of the
bug line. A finding 3+ lines away is a wrong comment, so it is a false
positive AND the bug is a miss.

The spec does not define FPR's denominator, so two numbers are reported:
  fpr_clean_prs   share of bug-free PRs on which at least one comment was
                  posted (FP / (FP + TN) at PR level; the headline FPR)
  false_discovery share of posted comments that are not real bugs (1 - P)
Line grounding: share of posted comments whose line range lies inside a
changed hunk's new side (a comment GitHub can place on the diff and that
points at code the PR touched). Evidence grounding: share of posted comments
that carry evidence quotes, all of which occur verbatim in the diff.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from ido.review.diffmodel import FileDiff, parse_files

MATCH_LINES = 2

TARGETS = {
    "f1": (">=", 0.75),
    "fpr_clean_prs": ("<=", 0.15),
    "line_grounding": (">=", 0.98),
}

# spec agent areas -> Ido finding categories
AREA_OF_CATEGORY = {
    "security": "security",
    "correctness": "logic",
    "concurrency": "logic",
    "contract": "logic",
    "performance": "quality",
    "tests": "quality",
    "style": "quality",
}


@dataclass
class CaseResult:
    case_id: str
    split: str
    group: str
    bugs: list[dict]
    posted: list[dict]  # {file_path, line_start, line_end, category, agent, evidence[]}
    latency_ms: float
    cost_usd: float | None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    error: str = ""
    matches: list[tuple[int, int]] = field(default_factory=list)  # (bug_idx, posted_idx)
    grounded: list[bool] = field(default_factory=list)
    evidence_grounded: list[bool | None] = field(default_factory=list)

    @property
    def tp(self) -> int:
        return len(self.matches)

    @property
    def fp(self) -> int:
        return len(self.posted) - self.tp

    @property
    def fn(self) -> int:
        return len(self.bugs) - self.tp


def _distance(finding: dict, bug_line: int) -> int:
    lo, hi = finding["line_start"], max(finding["line_start"], finding.get("line_end") or 0)
    if lo <= bug_line <= hi:
        return 0
    return min(abs(lo - bug_line), abs(hi - bug_line))


def match(bugs: list[dict], posted: list[dict]) -> list[tuple[int, int]]:
    pairs = sorted(
        (_distance(f, b["line_start"]), bi, fi)
        for bi, b in enumerate(bugs)
        for fi, f in enumerate(posted)
        if f["file_path"] == b["file_path"] and _distance(f, b["line_start"]) <= MATCH_LINES
    )
    used_b: set[int] = set()
    used_f: set[int] = set()
    out = []
    for _, bi, fi in pairs:
        if bi in used_b or fi in used_f:
            continue
        used_b.add(bi)
        used_f.add(fi)
        out.append((bi, fi))
    return sorted(out)


def _norm(text: str) -> str:
    return " ".join(text.split())


def score_case(result: CaseResult, files: list[dict]) -> CaseResult:
    diffs: dict[str, FileDiff] = {fd.new_path: fd for fd in parse_files(files)}
    diff_text = _norm("\n".join(f.get("patch") or "" for f in files).replace("\n+", "\n "))
    result.matches = match(result.bugs, result.posted)
    result.grounded = []
    result.evidence_grounded = []
    for f in result.posted:
        fd = diffs.get(f["file_path"])
        end = max(f["line_start"], f.get("line_end") or f["line_start"])
        result.grounded.append(fd is not None and fd.is_new_side_range(f["line_start"], end))
        quotes = [q for q in f.get("evidence") or [] if q.strip()]
        result.evidence_grounded.append(
            None if not quotes else all(_norm(q) in diff_text for q in quotes)
        )
    return result


def _ratio(num: float, den: float, empty: float | None = None) -> float | None:
    return round(num / den, 4) if den else empty


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct
    lo, hi = math.floor(k), math.ceil(k)
    return round(ordered[lo] + (ordered[hi] - ordered[lo]) * (k - lo), 1)


def aggregate(results: list[CaseResult]) -> dict:
    tp = sum(r.tp for r in results)
    fp = sum(r.fp for r in results)
    bugs = sum(len(r.bugs) for r in results)
    posted = tp + fp
    precision = _ratio(tp, posted)
    recall = _ratio(tp, bugs)
    f1 = (
        round(2 * precision * recall / (precision + recall), 4)
        if precision and recall
        else (0.0 if posted or bugs else None)
    )
    clean = [r for r in results if not r.bugs]
    flagged_clean = sum(1 for r in clean if r.posted)
    grounded = [g for r in results for g in r.grounded]
    ev = [e for r in results for e in r.evidence_grounded if e is not None]
    latencies = [r.latency_ms for r in results if not r.error]
    costs = [r.cost_usd for r in results if r.cost_usd is not None and not r.error]
    out: dict = {
        "cases": len(results),
        "errors": sum(1 for r in results if r.error),
        "bugs": bugs,
        "posted": posted,
        "tp": tp,
        "fp": fp,
        "fn": bugs - tp,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "clean_prs": len(clean),
        "fpr_clean_prs": _ratio(flagged_clean, len(clean)),
        "false_discovery": _ratio(fp, posted),
        "line_grounding": _ratio(sum(grounded), len(grounded)),
        "evidence_grounding": _ratio(sum(ev), len(ev)),
        "latency_ms_p50": percentile(latencies, 0.5),
        "latency_ms_p95": percentile(latencies, 0.95),
        "cost_usd_per_review": (
            round(sum(costs) / len(costs), 5) if len(costs) == len(latencies) and costs else None
        ),
        "tokens_per_review": (
            round(sum(r.prompt_tokens + r.completion_tokens for r in results) / len(results))
            if results
            else 0
        ),
    }
    out["targets"] = {
        name: _target_status(out.get(name), op, value) for name, (op, value) in TARGETS.items()
    }
    return out


def _target_status(value: float | None, op: str, target: float) -> dict:
    met: bool | None = None
    if value is not None:
        met = value >= target if op == ">=" else value <= target
    return {"value": value, "target": f"{op} {target}", "met": met}


def breakdown_by_area(results: list[CaseResult]) -> dict:
    """Recall per spec area (security / logic / quality) of the KNOWN bugs."""
    out: dict[str, dict] = {}
    for area in ("security", "logic", "quality"):
        total = caught = 0
        for r in results:
            matched = {bi for bi, _ in r.matches}
            for bi, b in enumerate(r.bugs):
                if AREA_OF_CATEGORY.get(b["category"]) == area:
                    total += 1
                    caught += bi in matched
        out[area] = {"bugs": total, "caught": caught, "recall": _ratio(caught, total)}
    return out


def breakdown_by_agent(results: list[CaseResult]) -> dict:
    """Posted comments and precision per producing agent / source."""
    out: dict[str, dict] = {}
    for r in results:
        matched = {fi for _, fi in r.matches}
        for fi, f in enumerate(r.posted):
            row = out.setdefault(f.get("agent") or "unknown", {"posted": 0, "tp": 0})
            row["posted"] += 1
            row["tp"] += fi in matched
    for row in out.values():
        row["fp"] = row["posted"] - row["tp"]
        row["precision"] = _ratio(row["tp"], row["posted"])
    return dict(sorted(out.items()))

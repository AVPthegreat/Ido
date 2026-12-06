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
bug's line range. A finding 3+ lines away is a wrong comment, so it is a false
positive AND the bug is a miss. A real-world bug can live in several hunks
(real_v1: the lines a security fix changed); such a bug lists them under
`locations`, and a comment near ANY of them matches that one bug (it is still
one bug: one true positive at most).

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
    # per pipeline stage: {"calls", "prompt_tokens", "completion_tokens", "cost_usd"}
    stages: dict[str, dict] = field(default_factory=dict)
    # stored but not posted findings, with the reason (diagnosis only; never scored)
    dropped: list[dict] = field(default_factory=list)
    # every raw draft the LLM agents produced, with its stage (offline gate
    # simulation: the gate can be re-run on these without new LLM calls)
    drafts: list[dict] = field(default_factory=list)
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


def _span(item: dict) -> tuple[int, int]:
    lo = item["line_start"]
    return lo, max(lo, item.get("line_end") or 0)


def _distance(finding: dict, bug: dict) -> int:
    """Lines between a finding's range and a bug location's range (0 = overlap)."""
    f_lo, f_hi = _span(finding)
    b_lo, b_hi = _span(bug)
    return max(0, b_lo - f_hi, f_lo - b_hi)


def _bug_distance(finding: dict, bug: dict) -> int | None:
    """Nearest distance to any location of the bug in the finding's file."""
    locations = bug.get("locations") or [bug]
    near = [
        _distance(finding, loc) for loc in locations if loc["file_path"] == finding["file_path"]
    ]
    return min(near) if near else None


def match(bugs: list[dict], posted: list[dict]) -> list[tuple[int, int]]:
    pairs = sorted(
        (d, bi, fi)
        for bi, b in enumerate(bugs)
        for fi, f in enumerate(posted)
        if (d := _bug_distance(f, b)) is not None and d <= MATCH_LINES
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
        "cost_usd_total": round(sum(costs), 5) if costs else None,
        "cost_usd_per_true_bug": (
            round(sum(costs) / tp, 5) if tp and len(costs) == len(latencies) and costs else None
        ),
        "tokens_per_review": (
            round(sum(r.prompt_tokens + r.completion_tokens for r in results) / len(results))
            if results
            else 0
        ),
    }
    out.update(proof_metrics(results))
    out["targets"] = {
        name: _target_status(out.get(name), op, value) for name, (op, value) in TARGETS.items()
    }
    return out


def proof_metrics(results: list[CaseResult]) -> dict:
    """Proof-carrying findings (ido.proof), for the Martian run (APPROVAL P0-1).

    proven            posted comments whose finding Ido PROVED with a failing test
    proven_tp         proven comments that match a known bug
    proven_precision  proven_tp / proven: how often "PROVEN" is right (target ~1.0)
    proven_share      proven / posted: share of comments a developer can check
                      with one command
    proof_attempted   posted comments a proof was attempted for (any status but
                      skipped or none); proof_rate = proven / proof_attempted
    Comments without a `proof` key (proof off) count as not proven.
    """
    proven = proven_tp = attempted = posted = 0
    for r in results:
        matched = {p_idx for _b, p_idx in r.matches}
        for idx, item in enumerate(r.posted):
            posted += 1
            status = item.get("proof")
            if status in ("proven", "not_proven", "error"):
                attempted += 1
            if status == "proven":
                proven += 1
                if idx in matched:
                    proven_tp += 1
    return {
        "proven": proven,
        "proven_tp": proven_tp,
        "proven_precision": _ratio(proven_tp, proven),
        "proven_share": _ratio(proven, posted),
        "proof_attempted": attempted,
        "proof_rate": _ratio(proven, attempted),
    }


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


def breakdown_by(results: list[CaseResult], key_of: dict[str, str]) -> dict:
    """Recall, posted comments and clean-PR false alarms per key (e.g. the
    case's language or project); `key_of` maps case_id -> key."""
    out: dict[str, dict] = {}
    for r in results:
        row = out.setdefault(
            key_of.get(r.case_id, "unknown"),
            {
                "cases": 0,
                "bugs": 0,
                "caught": 0,
                "posted": 0,
                "fp": 0,
                "clean_prs": 0,
                "flagged": 0,
            },
        )
        row["cases"] += 1
        row["bugs"] += len(r.bugs)
        row["caught"] += r.tp
        row["posted"] += len(r.posted)
        row["fp"] += r.fp
        if not r.bugs:
            row["clean_prs"] += 1
            row["flagged"] += bool(r.posted)
    for row in out.values():
        row["recall"] = _ratio(row["caught"], row["bugs"])
        row["precision"] = _ratio(row["posted"] - row["fp"], row["posted"])
        row["fpr_clean_prs"] = _ratio(row["flagged"], row["clean_prs"])
    return dict(sorted(out.items()))


def cost_by_stage(results: list[CaseResult]) -> dict:
    """Where the tokens and dollars go: totals per pipeline stage, and each
    stage's share of the run's known cost."""
    out: dict[str, dict] = {}
    for r in results:
        for stage, row in r.stages.items():
            acc = out.setdefault(
                stage, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0}
            )
            acc["calls"] += row["calls"]
            acc["prompt_tokens"] += row["prompt_tokens"]
            acc["completion_tokens"] += row["completion_tokens"]
            acc["cost_usd"] += row.get("cost_usd") or 0.0
    total = sum(row["cost_usd"] for row in out.values())
    for row in out.values():
        row["cost_usd"] = round(row["cost_usd"], 5)
        row["share"] = _ratio(row["cost_usd"], total)
    return dict(sorted(out.items()))


# ---------------------------------------------------------------- repeat runs
#
# One LLM run of a configuration is one sample: real_v2 showed a 0.04 F1 move
# between two runs of the same configuration, as large as most differences
# between configurations. `ido eval run --repeats N` runs every case N times
# and reports, per metric, the mean of the N run-level values and a 95%
# confidence interval for that mean (Student t with N-1 degrees of freedom:
# mean +- t * sd / sqrt(N)). It covers run-to-run (model) noise only; the
# per-case bootstrap covers case sampling. With N = 1 there is no interval.

REPEAT_METRICS = (
    "precision",
    "recall",
    "f1",
    "fpr_clean_prs",
    "false_discovery",
    "line_grounding",
    "cost_usd_per_review",
    "latency_ms_p50",
)

# two-sided 97.5% Student t quantiles, df 1..30 (beyond: the normal 1.96)
_T975 = (
    12.706, 4.303, 3.182, 2.776, 2.571, 2.447, 2.365, 2.306, 2.262, 2.228,
    2.201, 2.179, 2.160, 2.145, 2.131, 2.120, 2.110, 2.101, 2.093, 2.086,
    2.080, 2.074, 2.069, 2.064, 2.060, 2.056, 2.052, 2.048, 2.045, 2.042,
)  # fmt: skip


def t975(df: int) -> float:
    if df < 1:
        raise ValueError("a confidence interval needs at least 2 runs")
    return _T975[df - 1] if df <= len(_T975) else 1.96


def mean_ci(values: list[float | None]) -> dict:
    """Mean, sample sd and 95% CI of run-level values (None values skipped)."""
    xs = [float(v) for v in values if v is not None]
    n = len(xs)
    if not n:
        return {"n": 0, "mean": None, "sd": None, "ci95": None, "values": []}
    mean = sum(xs) / n
    if n == 1:
        return {"n": 1, "mean": round(mean, 5), "sd": None, "ci95": None, "values": xs}
    sd = math.sqrt(sum((x - mean) ** 2 for x in xs) / (n - 1))
    half = t975(n - 1) * sd / math.sqrt(n)
    return {
        "n": n,
        "mean": round(mean, 5),
        "sd": round(sd, 5),
        "ci95": [round(mean - half, 5), round(mean + half, 5)],
        "values": [round(x, 5) for x in xs],
    }


def repeat_summary(runs: list[dict], metrics: tuple[str, ...] = REPEAT_METRICS) -> dict:
    """`runs` = one `aggregate()` dict per repeat; mean and 95% CI per metric."""
    return {m: mean_ci([r.get(m) for r in runs]) for m in metrics}

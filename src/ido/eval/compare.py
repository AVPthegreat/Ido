"""Compare two eval run JSONs — the before/after table (plan Phase 6 DoD).

Usage: `ido eval-compare eval/results/<old>.json eval/results/<new>.json`
Prints a markdown table of aggregate metrics with deltas, plus the config
attribution of both runs so a comparison can never be unattributed.
"""

from __future__ import annotations

import json
from pathlib import Path

_ATTRIBUTION_KEYS = (
    "model",
    "prompt_version",
    "config_hash",
    "harness_version",
    "dataset",
    "runs_per_case",
    "simulated",
)
_SKIP_AGGREGATE = {"runs", "cases"}


def _load(path: str | Path) -> dict:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if "aggregate" not in data:
        raise ValueError(f"{path} is not an eval run JSON (missing aggregate)")
    return data


def render_compare(path_a: str | Path, path_b: str | Path) -> str:
    a, b = _load(path_a), _load(path_b)
    agg_a, agg_b = a["aggregate"], b["aggregate"]

    lines = [
        f"# Eval comparison — {a.get('dataset')} ",
        "",
        "| | A | B |",
        "|---|---|---|",
    ]
    for key in _ATTRIBUTION_KEYS:
        lines.append(f"| {key} | {a.get(key, '?')} | {b.get(key, '?')} |")
    lines += [
        "",
        "| metric | A | B | delta |",
        "|---|---|---|---|",
    ]
    for key in sorted(set(agg_a) | set(agg_b)):
        if key in _SKIP_AGGREGATE:
            continue
        va, vb = agg_a.get(key), agg_b.get(key)
        if not isinstance(va, int | float) or not isinstance(vb, int | float):
            continue
        delta = vb - va
        arrow = "↑" if delta > 0 else ("↓" if delta < 0 else "=")
        lines.append(f"| {key} | {va} | {vb} | {arrow} {delta:+.4g} |")
    lines += [
        "",
        "_Interpretation: recall up + precision not down = improvement; "
        "tokens/latency are part of the verdict, not a footnote._",
        "",
    ]
    return "\n".join(lines)

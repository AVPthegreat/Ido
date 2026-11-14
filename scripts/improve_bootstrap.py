"""Paired bootstrap of the F1 difference between two runs on the same split.

    python scripts/improve_bootstrap.py --split heldout BEFORE.json AFTER.json

Resamples cases (with replacement, 5,000 times, seed 7), recomputes F1 for both
runs on each resample and reports the mean difference and its 95% interval.
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path


def _rows(path: str, split: str) -> dict[str, dict]:
    report = json.loads(Path(path).read_text())
    data = next(iter(report["configs"].values()))
    return {r["case_id"]: r for r in data["cases"] if split == "all" or r["split"] == split}


def _f1(rows: list[dict]) -> float:
    tp = sum(r["tp"] for r in rows)
    fp = sum(r["fp"] for r in rows)
    bugs = sum(r["bugs"] for r in rows)
    p = tp / (tp + fp) if tp + fp else 0.0
    rc = tp / bugs if bugs else 0.0
    return 2 * p * rc / (p + rc) if p + rc else 0.0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="heldout")
    ap.add_argument("before")
    ap.add_argument("after")
    args = ap.parse_args()
    a, b = _rows(args.before, args.split), _rows(args.after, args.split)
    ids = sorted(set(a) & set(b))
    rng = random.Random(7)
    diffs = []
    for _ in range(5000):
        sample = [rng.choice(ids) for _ in ids]
        diffs.append(_f1([b[i] for i in sample]) - _f1([a[i] for i in sample]))
    diffs.sort()
    lo, hi = diffs[int(0.025 * len(diffs))], diffs[int(0.975 * len(diffs))]
    point = _f1([b[i] for i in ids]) - _f1([a[i] for i in ids])
    print(f"cases {len(ids)}  F1 diff {point:+.3f}  95% CI [{lo:+.3f}, {hi:+.3f}]")


if __name__ == "__main__":
    main()

"""Estimate what a full real_v3 run costs, from prompt sizes and real_v2's measured bills.

    python scripts/real_v3_cost_estimate.py [--out eval/results/real_v3/cost_estimate.json]

No model is called. The offline fake provider runs the REAL pipeline on every case of
real_v2 and real_v3 and records the size of every prompt it builds (characters / 4,
the same estimate for both datasets). The ratio real_v3 / real_v2 of input tokens per
review, applied to the input part of each configuration's MEASURED real_v2 cost per
review (docs/report/real_world_v2.md, improvements.md), gives real_v3's input cost;
output is scaled by the ratio of changed lines, capped at 3x (larger PRs give more
findings, but the reviewer's answer is bounded). It is an estimate, not a bill: the
pilot (one configuration, a few cases, real calls) checks it.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

# measured on real_v2, USD per review, and the input-token share of that bill
# (Sonnet 5.5 $2/$10, Haiku 5.5 $0.10/$0.50 per Mtok; input tokens from the runs)
MEASURED = {
    "single Sonnet (quality v2, the default)": {
        "config": "single",
        "usd": 0.0150,
        "input_tokens": 4650,
        "usd_per_in_tok": 2e-6,
    },
    "single Haiku (quality v2, budget tier)": {
        "config": "single",
        "usd": 0.0015,
        "input_tokens": 4650,
        "usd_per_in_tok": 0.1e-6,
    },
    "multi v2, all Haiku": {
        "config": "multi",
        "usd": 0.0042,
        "input_tokens": None,  # unknown split: the whole bill is scaled
        "usd_per_in_tok": 0.1e-6,
    },
    "multi, default routing (Sonnet security + verifier)": {
        "config": "multi",
        "usd": 0.0135,
        "input_tokens": None,
        "usd_per_in_tok": None,  # mixed models: the whole bill is scaled
    },
    "PR-Agent 0.49 /review (Sonnet)": {
        "config": "single",  # one call over the diff, like the single reviewer
        "usd": 0.0128,
        "input_tokens": None,
        "usd_per_in_tok": None,
    },
}


def prompt_tokens_per_review(dataset: Path, config: str) -> tuple[float, float]:
    from ido.bench.runner import run_bench

    with tempfile.TemporaryDirectory(dir="/tmp/claude-1001") as tmp:
        out = run_bench(
            dataset_dir=dataset, configs=[config], llm_mode="fake", results_dir=Path(tmp)
        )
    c = out["configs"][config]
    n = c["overall"]["cases"]
    prompt = sum(row["prompt_tokens"] for row in c["cost_by_stage"].values())
    return prompt / n, c["overall"]["errors"]


def changed_lines(dataset: Path) -> float:
    vals = []
    for p in (dataset / "cases").glob("*.json"):
        files = json.loads(p.read_text())["files"]
        vals.append(sum(f.get("additions", 0) + f.get("deletions", 0) for f in files))
    return statistics.mean(vals)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "eval/results/real_v3/cost_estimate.json"))
    args = ap.parse_args()
    v2 = ROOT / "eval/datasets/real_v2"
    v3 = ROOT / "eval/datasets/real_v3"
    sizes = {}
    for config in ("single", "multi"):
        a, ea = prompt_tokens_per_review(v2, config)
        b, eb = prompt_tokens_per_review(v3, config)
        sizes[config] = {"real_v2": round(a), "real_v3": round(b), "ratio": round(b / a, 2)}
        sizes[config]["errors"] = {"real_v2": ea, "real_v3": eb}
    lines = {"real_v2": round(changed_lines(v2), 1), "real_v3": round(changed_lines(v3), 1)}
    out_ratio = min(3.0, lines["real_v3"] / lines["real_v2"])
    rows = {}
    for name, m in MEASURED.items():
        ratio = sizes[m["config"]]["ratio"]
        if m["usd_per_in_tok"] and m["input_tokens"]:
            usd_in = m["input_tokens"] * m["usd_per_in_tok"]
            usd_out = max(0.0, m["usd"] - usd_in)
            est = usd_in * ratio + usd_out * out_ratio
        else:  # unknown split: scale the whole bill by the larger of the two ratios
            est = m["usd"] * max(ratio, out_ratio)
        rows[name] = {"real_v2_usd_per_review": m["usd"], "real_v3_usd_per_review": round(est, 4)}
    result = {
        "method": __doc__.strip().splitlines()[3:10],
        "prompt_tokens_per_review_fake_estimate": sizes,
        "mean_changed_lines": lines,
        "output_scale": round(out_ratio, 2),
        "configs": rows,
    }
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(json.dumps(result, indent=1) + "\n", encoding="utf-8")
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    main()

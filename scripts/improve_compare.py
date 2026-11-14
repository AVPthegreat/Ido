"""Before/after table for the quality-v2 work (eval/results/improve/).

    python scripts/improve_compare.py --split heldout \
        base-single=eval/results/real_v2/runs/base-single.json \
        new-single=eval/results/improve/runs/heldout-single-v3.json ...

Each run JSON is an `ido eval run` report; the first config in it is used (or
name=path#config). Metrics are recomputed from the per-case rows of the chosen
split, so runs over different case sets (all 407 vs heldout only) compare on
exactly the same cases. Prints Markdown and writes nothing.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

DATASET = Path("eval/datasets/real_v2/cases")


def _lang(case_id: str) -> str:
    return json.loads((DATASET / f"{case_id}.json").read_text())["language"]


def metrics(rows: list[dict]) -> dict:
    tp = sum(r["tp"] for r in rows)
    fp = sum(r["fp"] for r in rows)
    bugs = sum(r["bugs"] for r in rows)
    p = tp / (tp + fp) if tp + fp else 0.0
    rc = tp / bugs if bugs else 0.0
    f1 = 2 * p * rc / (p + rc) if p + rc else 0.0
    clean = [r for r in rows if r["bugs"] == 0]
    flagged = sum(1 for r in clean if r["posted"])
    costs = [r["cost_usd"] for r in rows if r.get("cost_usd") is not None]
    return {
        "cases": len(rows),
        "tp": tp,
        "fp": fp,
        "bugs": bugs,
        "precision": p,
        "recall": rc,
        "f1": f1,
        "clean_flagged": flagged / len(clean) if clean else 0.0,
        "usd": sum(costs) / len(costs) if costs else 0.0,
        "errors": sum(1 for r in rows if r.get("error")),
    }


def load(spec: str, split: str) -> tuple[str, list[dict]]:
    name, _, path = spec.partition("=")
    path, _, cfg = path.partition("#")
    report = json.loads(Path(path).read_text())
    configs = report["configs"]
    data = configs[cfg] if cfg else next(iter(configs.values()))
    rows = [r for r in data["cases"] if split == "all" or r["split"] == split]
    return name, rows


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--split", default="heldout")
    ap.add_argument("runs", nargs="+")
    args = ap.parse_args()
    runs = [load(s, args.split) for s in args.runs]
    print(
        "| run | cases | precision | recall | F1 | clean PRs flagged | USD / review | "
        "JS recall | TS recall |"
    )
    print("|---|---|---|---|---|---|---|---|---|")
    langs = {r["case_id"]: _lang(r["case_id"]) for _, rows in runs for r in rows}
    per_lang: dict[str, dict[str, dict]] = {}
    for name, rows in runs:
        m = metrics(rows)
        by = {
            lang: metrics([r for r in rows if langs[r["case_id"]] == lang])
            for lang in sorted(set(langs.values()))
        }
        per_lang[name] = by
        print(
            f"| {name} | {m['cases']} | {m['precision']:.1%} | {m['recall']:.1%} | {m['f1']:.3f} | "
            f"{m['clean_flagged']:.1%} | ${m['usd']:.4f} | {by['javascript']['recall']:.1%} | "
            f"{by['typescript']['recall']:.1%} |"
        )
    print()
    print("Recall by language (bugs caught / bugs), clean PRs flagged in brackets:")
    print()
    names = [n for n, _ in runs]
    print("| language | " + " | ".join(names) + " |")
    print("|---|" + "---|" * len(names))
    for lang in sorted(set(langs.values())):
        cells = []
        for n in names:
            m = per_lang[n][lang]
            cells.append(f"{m['tp']}/{m['bugs']} ({m['clean_flagged']:.0%})")
        print(f"| {lang} | " + " | ".join(cells) + " |")


if __name__ == "__main__":
    main()

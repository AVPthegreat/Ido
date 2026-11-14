"""Second, stricter scoring for real_v2: does a location-matched comment describe the bug?

    IDO_LLM_API_KEY=... python scripts/real_v2_judge.py eval/results/real_v2/runs.json [--max-usd 1]

The benchmark's matcher credits a comment that sits within 2 lines of a labelled bug
line, whatever it says. On reversed fixes the changed hunk IS the bug, so a reviewer
that comments on every hunk gets location credit for free. This script asks a judge
model (Sonnet 5.5, default sampling; a Haiku judge was tried first and rejected
clearly correct matches, see the report), for every bug a run caught by location, whether any
of the matched comments' titles describes that bug. The judge sees only the bug's
one-line description and the comment titles, never which tool wrote them. Verdicts are
cached in eval/results/real_v2/judge.json (keyed by bug and comment text), so re-runs
cost nothing; the analysis reads that file to report "caught with the right reason".
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ido.bench.metrics import match  # noqa: E402

CASES = ROOT / "eval" / "datasets" / "real_v2" / "cases"
CACHE = ROOT / "eval" / "results" / "real_v2" / "judge.json"
MODEL = "anthropic/claude-sonnet-5-5"
PRICE_IN, PRICE_OUT = 2.0 / 1e6, 10.0 / 1e6  # src/ido/bench/pricing.py list prices
PROMPT = """You check a code-review benchmark. A pull request contains one known bug:

BUG: {why}

A reviewer left these comments on the lines of that bug (titles only):
{titles}

Does at least one comment identify this bug (the same problem, even in other words or
more generally), rather than something else on the same lines (style, naming, an
unrelated issue)? Answer with exactly one word: YES or NO."""


def key_of(why: str, titles: list[str]) -> str:
    raw = json.dumps([why, sorted(titles)], ensure_ascii=False)
    return hashlib.sha256(raw.encode()).hexdigest()[:20]


def pairs(run_json: str, config: str) -> list[tuple[str, str, list[str]]]:
    """(case_id, bug why, titles of the comments matched to the bug) for each caught bug."""
    out = []
    for case in json.loads(Path(run_json).read_text())["configs"][config]["cases"]:
        if not case["bugs"] or not case["tp"]:
            continue
        gt = json.loads((CASES / f"{case['case_id']}.json").read_text())["ground_truth"]
        found = match(gt, case["posted"])
        for bi in sorted({b for b, _ in found}):
            titles = {  # every comment within the matcher's reach of this bug
                p.get("title") or "(no title)" for p in case["posted"] if match([gt[bi]], [p])
            }
            out.append((case["case_id"], gt[bi]["why"], sorted(titles)))
    return out


def main() -> None:
    import litellm

    ap = argparse.ArgumentParser()
    ap.add_argument("runs")
    ap.add_argument("--max-usd", type=float, default=1.0)
    args = ap.parse_args()
    cache = json.loads(CACHE.read_text()) if CACHE.is_file() else {}
    spent = 0.0
    todo = {}
    for run in json.loads(Path(args.runs).read_text()):
        if run["config"] in ("pragent", "static"):
            continue  # PR-Agent titles are generic categories (see real_v2_analysis.py)
        for _cid, why, titles in pairs(str(ROOT / run["json"]), run["config"]):
            k = key_of(why, titles)
            if k not in cache:
                todo[k] = (why, titles)
    print(f"{len(todo)} new judgements", file=sys.stderr)
    for i, (k, (why, titles)) in enumerate(todo.items()):
        if spent >= args.max_usd:
            print(f"stopped at the ${args.max_usd} cap", file=sys.stderr)
            break
        resp = litellm.completion(
            model=MODEL,
            messages=[
                {
                    "role": "user",
                    "content": PROMPT.format(why=why, titles="\n".join(f"- {t}" for t in titles)),
                }
            ],
            max_tokens=5,
            api_key=os.environ["IDO_LLM_API_KEY"],
        )
        text = (resp.choices[0].message.content or "").strip().upper()
        u = resp.usage
        spent += u.prompt_tokens * PRICE_IN + u.completion_tokens * PRICE_OUT
        cache[k] = {"yes": text.startswith("YES"), "why": why, "titles": titles}
        if i % 50 == 0:
            CACHE.write_text(json.dumps(cache, indent=1, ensure_ascii=False) + "\n")
    CACHE.write_text(json.dumps(cache, indent=1, ensure_ascii=False) + "\n")
    print(f"judged {len(cache)} total, spent ${spent:.4f} this run", file=sys.stderr)


if __name__ == "__main__":
    main()

"""Combine the real_v2 benchmark runs into one summary, tables, SVG charts and the
tool comparison matrix.

    python scripts/real_v2_analysis.py eval/results/real_v2/runs.json

`runs.json` lists the measured runs: [{"label", "json", "config", "what"}] (optional
"variant": runs with the same variant are repeats; optional "ido": true for Ido
configurations). Every number comes from those reports and from the dataset
(eval/datasets/real_v2): bug class, language, project size (GitHub stars, in
the dataset's repos.json) and diff size are read from the cases, never guessed.
Writes eval/results/real_v2/{summary.json, results.md, matrix.json, *.svg}.

Uncertainty: 95% intervals by a case-level bootstrap (2,000 resamples, fixed
seed) on recall, precision, F1 and the clean-PR false-alarm rate.
"""

from __future__ import annotations

import json
import math
import random
import sys
from pathlib import Path
from xml.sax.saxutils import escape

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import real_v1_analysis as v1  # noqa: E402

DATA = ROOT / "eval" / "datasets" / "real_v2"
OUT = ROOT / "eval" / "results" / "real_v2"
v1.DATASET = DATA / "cases"
v1.OUT = OUT
CLASSES = ["security", "logic", "concurrency", "resource", "error-handling", "quality"]
SIZE_BUCKETS = [(0, 5, "1-5 lines"), (6, 15, "6-15"), (16, 40, "16-40"), (41, 10**9, "41+")]
STAR_BUCKETS = [(0, 999, "<1k stars"), (1000, 9999, "1k-10k"), (10000, 49999, "10k-50k")]
STAR_BUCKETS.append((50000, 10**9, "50k+"))
pct, num = v1.pct, v1.num
PRS_PER_DEV_MONTH = 60  # assumption for the per-developer-month cost


def case_meta() -> dict[str, dict]:
    stars = json.loads((DATA / "repos.json").read_text())
    meta = {}
    for p in sorted((DATA / "cases").glob("*.json")):
        c = json.loads(p.read_text())
        lines = sum(f["additions"] + f["deletions"] for f in c["files"])
        s = stars.get(c["source"]["repo"], {}).get("stars")
        meta[c["case_id"]] = {
            "group": c["group"],
            "language": c["language"],
            "repo": c["source"]["repo"],
            "diff_lines": lines,
            "diff_bucket": next(n for lo, hi, n in SIZE_BUCKETS if lo <= lines <= hi),
            "stars": s,
            "size_bucket": "unknown"
            if s is None
            else next(n for lo, hi, n in STAR_BUCKETS if lo <= s <= hi),
            "why": c["ground_truth"][0]["why"] if c["ground_truth"] else "",
            "from_real_v1": (ROOT / "eval/datasets/real_v1/cases" / p.name).is_file(),
        }
    return meta


def tally(cases: list[dict]) -> dict:
    bugs = sum(c["bugs"] for c in cases)
    tp = sum(c["tp"] for c in cases)
    posted = sum(c["tp"] + c["fp"] for c in cases)
    clean = [c for c in cases if c["bugs"] == 0]
    flagged = sum(1 for c in clean if c["tp"] + c["fp"] > 0)
    p = tp / posted if posted else None
    r = tp / bugs if bugs else None
    f1 = 2 * p * r / (p + r) if p and r else 0.0
    return {
        "cases": len(cases),
        "bugs": bugs,
        "caught": tp,
        "posted": posted,
        "precision": p,
        "recall": r,
        "f1": f1,
        "clean_prs": len(clean),
        "flagged": flagged,
        "fpr_clean_prs": flagged / len(clean) if clean else None,
    }


def bootstrap(cases: list[dict], n: int = 2000, seed: int = 11) -> dict:
    rng = random.Random(seed)
    keys = ("precision", "recall", "f1", "fpr_clean_prs")
    draws: dict[str, list[float]] = {k: [] for k in keys}
    for _ in range(n):
        t = tally([cases[rng.randrange(len(cases))] for _ in cases])
        for k in keys:
            if t[k] is not None:
                draws[k].append(t[k])
    out = {}
    for k, v in draws.items():
        v.sort()
        out[k] = [v[int(0.025 * len(v))], v[int(0.975 * len(v)) - 1]] if v else None
    return out


def breakdown(cases: list[dict], meta: dict, key: str) -> dict:
    groups: dict[str, list[dict]] = {}
    for c in cases:
        groups.setdefault(meta[c["case_id"]][key], []).append(c)
    return {k: tally(v) for k, v in sorted(groups.items())}


def by_class(cases: list[dict], meta: dict) -> dict:
    out = {}
    for cls in CLASSES:
        sel = [c for c in cases if meta[c["case_id"]]["group"] == cls]
        t = tally(sel)
        out[cls] = {"bugs": t["bugs"], "caught": t["caught"], "recall": t["recall"]}
    return out


def judged(row: dict, verdicts: dict) -> dict | None:
    """Location-matched bugs whose matched comments the judge says describe the bug
    (scripts/real_v2_judge.py). None when the run was not judged."""
    import real_v2_judge as judge

    if not verdicts:
        return None
    ok = seen = 0
    for _cid, why, titles in judge.pairs(str(ROOT / row["json"]), row["config"]):
        v = verdicts.get(judge.key_of(why, titles))
        if v is None:
            return None
        seen += 1
        ok += v["yes"]
    bugs = row["overall"]["bugs"]
    posted = row["overall"]["posted"]
    p = ok / posted if posted else None
    rr = ok / bugs if bugs else None
    return {
        "caught_by_location": seen,
        "caught_with_reason": ok,
        "recall": rr,
        "precision": p,
        "f1": 2 * p * rr / (p + rr) if p and rr else 0.0,
    }


def caught_ids(row: dict) -> set[str]:
    return {c["case_id"] for c in row["cases"] if c["bugs"] and c["tp"] > 0}


def flagged_ids(row: dict) -> set[str]:
    return {c["case_id"] for c in row["cases"] if not c["bugs"] and c["tp"] + c["fp"] > 0}


def frontier(rows: list[dict]) -> list[str]:
    """Labels on the cost/F1 Pareto frontier (no other run is cheaper AND better)."""
    pts = [
        (r["label"], r["overall"]["cost_usd_per_review"], r["overall"]["f1"])
        for r in rows
        if r["overall"]["cost_usd_per_review"]
    ]
    return [
        lab
        for lab, c, f in pts
        if not any((c2 <= c and f2 > f) or (c2 < c and f2 >= f) for _, c2, f2 in pts)
    ]


def scatter(rows: list[dict], on_front: list[str], path: Path, n_cases: int) -> None:
    pts = [
        (r["label"], r["overall"]["cost_usd_per_review"], r["overall"]["f1"], r.get("ci"))
        for r in rows
        if r["overall"]["cost_usd_per_review"] and r["overall"]["f1"] is not None
    ]
    left, top, w, h = 70, 50, 560, 300
    width, height = left + w + 230, top + h + 60
    lo = math.floor(math.log10(min(p[1] for p in pts)) - 0.15)
    hi = math.ceil(math.log10(max(p[1] for p in pts)) + 0.15)
    span = max(1, hi - lo)

    def px(c: float) -> float:
        return left + w * (math.log10(c) - lo) / span

    def py(f: float) -> float:
        return top + h - h * f

    body = []
    for t in range(0, 101, 25):
        y = py(t / 100)
        body.append(f"<line x1='{left}' x2='{left + w}' y1='{y}' y2='{y}' stroke='{v1.GRID}'/>")
        body.append(
            f"<text x='{left - 8}' y='{y + 4}' {v1.FONT} font-size='11' fill='{v1.INK2}' "
            f"text-anchor='end'>{t / 100:.2f}</text>"
        )
    for e in range(lo, hi + 1):
        x = px(10**e)
        body.append(f"<line x1='{x}' x2='{x}' y1='{top}' y2='{top + h}' stroke='{v1.GRID}'/>")
        body.append(
            f"<text x='{x}' y='{top + h + 18}' {v1.FONT} font-size='11' fill='{v1.INK2}' "
            f"text-anchor='middle'>${10**e:g}</text>"
        )
    body.append(
        f"<text x='{left + w / 2}' y='{top + h + 40}' {v1.FONT} font-size='12' "
        f"fill='{v1.INK2}' text-anchor='middle'>USD per review (log scale)</text>"
    )
    body.append(
        f"<text x='18' y='{top + h / 2}' {v1.FONT} font-size='12' fill='{v1.INK2}' "
        f"transform='rotate(-90 18 {top + h / 2})' text-anchor='middle'>F1 (95% CI)</text>"
    )
    for i, (label, cost, f1, ci) in enumerate(pts):
        color = v1.SERIES[i % len(v1.SERIES)]
        if ci and ci.get("f1"):
            body.append(
                f"<line x1='{px(cost):.1f}' x2='{px(cost):.1f}' y1='{py(ci['f1'][0]):.1f}' "
                f"y2='{py(ci['f1'][1]):.1f}' stroke='{color}' stroke-width='2' opacity='0.5'/>"
            )
        ring = (
            f"stroke='{v1.INK}' stroke-width='2'"
            if label in on_front
            else (f"stroke='{v1.SURFACE}' stroke-width='2'")
        )
        body.append(
            f"<circle cx='{px(cost):.1f}' cy='{py(f1):.1f}' r='6' fill='{color}' {ring}>"
            f"<title>{escape(label)}: F1 {f1:.3f}, ${cost:.4f}/review</title></circle>"
        )
        ly = top + 10 + i * 20
        body.append(f"<circle cx='{left + w + 22}' cy='{ly}' r='5' fill='{color}'/>")
        mark = " (frontier)" if label in on_front else ""
        body.append(
            f"<text x='{left + w + 32}' y='{ly + 4}' {v1.FONT} font-size='12' fill='{v1.INK}'>"
            f"{escape(label + mark)}</text>"
        )
    title = f"Cost per review vs F1 (real_v2, {n_cases} cases; ringed = cost/quality frontier)"
    path.write_text(v1._svg(width, height, title, body) + "\n", encoding="utf-8")


def matrix(rows: list[dict], summary_runs: dict) -> dict:
    """The tool comparison matrix: measured cells from our runs, published cells
    from eval/results/real_v2/competitors.json (vendor pages, with URL and date)."""
    pub = json.loads((OUT / "competitors.json").read_text())
    ido = summary_runs.get(pub["ido_run"])
    pra = summary_runs.get(pub["pragent_run"])

    def measured(r: dict | None, label: str) -> dict:
        if r is None:
            return {}
        o, cls = r["overall"], r["by_class"]
        return {
            "recall": {"value": o["recall"], "ci95": r["ci"]["recall"], "status": "measured"},
            "precision": {
                "value": o["precision"],
                "ci95": r["ci"]["precision"],
                "status": "measured",
            },
            "false_alarms_clean": {
                "value": o["fpr_clean_prs"],
                "ci95": r["ci"]["fpr_clean_prs"],
                "status": "measured",
            },
            "security_recall": {"value": cls["security"]["recall"], "status": "measured"},
            "time_to_first_review": {
                "value_s_p50": o["latency_ms_p50"] / 1000 if o["latency_ms_p50"] else None,
                "value_s_p95": o["latency_ms_p95"] / 1000 if o["latency_ms_p95"] else None,
                "status": "measured",
                "note": "wall time of the review call on an excerpt, not including GitHub webhook delivery",
            },
            "cost_to_serve_usd_per_review": {
                "value": o["cost_usd_per_review"],
                "status": "measured",
                "note": f"LLM tokens at list API prices, run '{label}'",
            },
        }

    out = {
        "dataset": "real_v2",
        "accessed": pub["accessed"],
        "legend": pub["legend"],
        "metrics": pub["metrics"],
        "tools": {},
    }
    for name, tool in pub["tools"].items():
        cells = dict(tool["cells"])
        if name == "Ido":
            cells.update(measured(ido, pub["ido_run"]))
            if ido:
                per = ido["overall"]["cost_usd_per_review"]
                cells["price"] = {
                    "status": "measured",
                    "text": "No list price (not sold yet). Cost-to-serve (LLM tokens at API list "
                    f"prices, run '{pub['ido_run']}'): ${per:.4f} per review, "
                    f"${per * PRS_PER_DEV_MONTH:.2f} per developer-month at "
                    f"{PRS_PER_DEV_MONTH} reviews; server cost not included.",
                    "usd_per_review": per,
                    "usd_per_dev_month": per * PRS_PER_DEV_MONTH,
                    "assumption_reviews_per_dev_month": PRS_PER_DEV_MONTH,
                }
        if name == "Qodo (PR-Agent / Qodo Merge)":
            cells.update(
                {
                    k: {**v, "note": "PR-Agent open source on Sonnet 5.5, our run"}
                    for k, v in measured(pra, pub["pragent_run"]).items()
                }
            )
        out["tools"][name] = cells
    return out


def main() -> None:
    runs = json.loads(Path(sys.argv[1]).read_text())
    rows = v1.load(runs)
    meta = case_meta()
    jpath = OUT / "judge.json"
    verdicts = json.loads(jpath.read_text()) if jpath.is_file() else {}
    for r in rows:
        r["start_line"] = v1.start_line_rescore(r)
        # PR-Agent's issue titles are generic categories ("Possible Bug"); our driver
        # stored no explanation text, so a titles-only judgement would be unfair to it.
        r["judged"] = None if r["config"] == "pragent" else judged(r, verdicts)
        r["ci"] = bootstrap(r["cases"])
        r["by_class"] = by_class(r["cases"], meta)
        r["by_lang2"] = breakdown(r["cases"], meta, "language")
        r["by_diff"] = breakdown(r["cases"], meta, "diff_bucket")
        r["by_size"] = breakdown(r["cases"], meta, "size_bucket")
        r["by_origin"] = breakdown(
            r["cases"],
            {
                k: {"o": "real_v1 subset" if m["from_real_v1"] else "new in v2"}
                for k, m in meta.items()
            },
            "o",
        )
    OUT.mkdir(parents=True, exist_ok=True)
    labels = [r["label"] for r in rows]
    n_cases = len(meta)
    v1.grouped_bars(
        f"Precision, recall, F1, false alarms on real-world PRs (real_v2, {n_cases} cases)",
        labels,
        ["precision", "recall", "F1", "clean PRs flagged (FPR)"],
        [
            [
                r["overall"]["precision"],
                r["overall"]["recall"],
                r["overall"]["f1"],
                r["overall"]["fpr_clean_prs"],
            ]
            for r in rows
        ],
        OUT / "real_v2-quality.svg",
    )
    classes = [c for c in CLASSES if any(r["by_class"][c]["bugs"] for r in rows)]
    v1.grouped_bars(
        "Recall by bug class",
        labels,
        classes,
        [[r["by_class"][c]["recall"] for c in classes] for r in rows],
        OUT / "real_v2-recall-by-class.svg",
    )
    langs = sorted({m["language"] for m in meta.values()})
    v1.grouped_bars(
        "Recall by language",
        labels,
        langs,
        [[r["by_lang2"].get(lg, {}).get("recall") for lg in langs] for r in rows],
        OUT / "real_v2-recall-by-language.svg",
    )
    v1.grouped_bars(
        "False alarms on clean PRs by language (lower is better)",
        labels,
        langs,
        [[r["by_lang2"].get(lg, {}).get("fpr_clean_prs") for lg in langs] for r in rows],
        OUT / "real_v2-fpr-by-language.svg",
    )
    on_front = frontier(rows)
    scatter(rows, on_front, OUT / "real_v2-cost-vs-f1.svg", n_cases)
    v1.stage_bars(rows, OUT / "real_v2-cost-by-stage.svg")

    # where Ido wins and loses, by case (for the write-up's examples)
    ido = [r for r in rows if r.get("ido")]
    pra = next((r for r in rows if r["config"] == "pragent"), None)
    bug_ids = {k for k, m in meta.items() if m["group"] != "clean"}
    caught_by_all_ido = set.intersection(*(caught_ids(r) for r in ido)) if ido else set()
    caught_by_any_ido = set.union(*(caught_ids(r) for r in ido)) if ido else set()
    examples = {
        "ido_caught_every_run": sorted(caught_by_all_ido),
        "ido_missed_every_run": sorted(bug_ids - caught_by_any_ido),
        "pragent_only": sorted(caught_ids(pra) - caught_by_any_ido) if pra else [],
        "ido_only": sorted(caught_by_all_ido - caught_ids(pra)) if pra else [],
        "clean_flagged_by_every_ido_run": sorted(set.intersection(*(flagged_ids(r) for r in ido)))
        if ido
        else [],
    }

    summary_runs = {}
    keep = (
        "label",
        "config",
        "what",
        "json",
        "model",
        "routing",
        "overall",
        "splits",
        "by_area",
        "cost_by_stage",
        "by_agent",
        "start_line",
        "variant",
        "ci",
        "by_class",
        "by_lang2",
        "by_diff",
        "by_size",
        "by_origin",
        "judged",
    )
    for r in rows:
        summary_runs[r["label"]] = {k: r.get(k) for k in keep}
    summary = {
        "dataset": "real_v2",
        "cases": n_cases,
        "frontier": on_front,
        "examples": {
            k: [
                {"case_id": c, **{x: meta[c][x] for x in ("group", "language", "repo", "why")}}
                for c in v
            ]
            for k, v in examples.items()
        },
        "runs": list(summary_runs.values()),
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    if (OUT / "competitors.json").is_file():
        (OUT / "matrix.json").write_text(
            json.dumps(matrix(rows, summary_runs), indent=2) + "\n", encoding="utf-8"
        )

    md = [
        "# real_v2 results (generated by scripts/real_v2_analysis.py)",
        "",
        f"{n_cases} cases. 95% intervals: case-level bootstrap, 2,000 resamples.",
        "",
        "## Headline (all cases)",
        "",
        "| run | what | P | R | F1 (95% CI) | FPR clean PRs | p50 s | p95 s | USD/review | USD per true bug | errors |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        o, ci = r["overall"], r["ci"]
        f1ci = f" ({ci['f1'][0]:.2f}-{ci['f1'][1]:.2f})" if ci.get("f1") else ""
        md.append(
            f"| {r['label']} | {r['what']} | {pct(o['precision'])} | {pct(o['recall'])} | "
            f"{num(o['f1'])}{f1ci} | {pct(o['fpr_clean_prs'])} | "
            f"{num(o['latency_ms_p50'] and o['latency_ms_p50'] / 1000, '{:.1f}')} | "
            f"{num(o['latency_ms_p95'] and o['latency_ms_p95'] / 1000, '{:.1f}')} | "
            f"{num(o['cost_usd_per_review'], '{:.4f}')} | "
            f"{num(o.get('cost_usd_per_true_bug'), '{:.4f}')} | {o['errors']} |"
        )
    md += [
        "",
        f"Cost/quality frontier (no run is both cheaper and better): {', '.join(on_front)}.",
        "",
    ]
    md += [
        "## Strict scoring: each comment cut to its first line",
        "",
        "| run | TP (normal) | TP (first line) | P | R | F1 (first line) | F1 (normal) |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        s1 = r["start_line"]
        md.append(
            f"| {r['label']} | {r['overall']['tp']} | {s1['tp']} | {pct(s1['precision'])} | "
            f"{pct(s1['recall'])} | {num(s1['f1'])} | {num(r['overall']['f1'])} |"
        )

    md += [
        "",
        "## Strictest: caught AND the comment names the bug (LLM judge)",
        "",
        "A location match only says a comment sat on the bug's lines. Here a judge model",
        "(Sonnet 5.5, scripts/real_v2_judge.py) read the bug's one-line description and the",
        "titles of the comments on those lines, blind to the tool, and answered whether one",
        "of them names that bug. Titles only, so this is a conservative lower bound.",
        "Precision here = comments that name a known bug / all comments.",
        "",
        "| run | caught by location | caught with the right reason | recall | precision | F1 |",
        "|---|---|---|---|---|---|",
    ]
    for r in rows:
        j = r.get("judged")
        if j:
            md.append(
                f"| {r['label']} | {j['caught_by_location']} | {j['caught_with_reason']} | "
                f"{pct(j['recall'])} | {pct(j['precision'])} | {num(j['f1'])} |"
            )
        else:
            why = (
                "not comparable: its titles are generic categories and its explanation text was not stored"
                if r["config"] == "pragent"
                else "not judged"
            )
            md.append(f"| {r['label']} | {r['overall']['tp']} | {why} | - | - | - |")

    def table(title: str, key: str, cols: list[str], cell) -> None:
        md.extend(
            [
                "",
                f"## {title}",
                "",
                "| run | " + " | ".join(cols) + " |",
                "|---|" + "---|" * len(cols),
            ]
        )
        for r in rows:
            md.append(f"| {r['label']} | " + " | ".join(cell(r[key].get(c)) for c in cols) + " |")

    def rec(t: dict | None) -> str:
        if not t or not t.get("bugs"):
            return "-"
        return f"{t['caught']}/{t['bugs']} ({pct(t['recall'])})"

    def fpr(t: dict | None) -> str:
        if not t or not t.get("clean_prs"):
            return "-"
        return f"{t['flagged']}/{t['clean_prs']} ({pct(t['fpr_clean_prs'])})"

    def f1c(t: dict | None) -> str:
        return "-" if not t or not t.get("bugs") else num(t["f1"], "{:.2f}")

    table("Recall by bug class", "by_class", classes, rec)
    table("Recall by language", "by_lang2", langs, rec)
    table("F1 by language", "by_lang2", langs, f1c)
    table("False alarms on clean PRs by language", "by_lang2", langs, fpr)
    sizes = [n for _, _, n in SIZE_BUCKETS]
    table("Recall by diff size (changed lines in the PR)", "by_diff", sizes, rec)
    table("False alarms by diff size", "by_diff", sizes, fpr)
    stars = [n for _, _, n in STAR_BUCKETS]
    table("Recall by project size (GitHub stars)", "by_size", stars, rec)
    table("False alarms by project size", "by_size", stars, fpr)
    table("real_v1 subset vs new cases (recall)", "by_origin", ["real_v1 subset", "new in v2"], rec)
    table(
        "real_v1 subset vs new cases (false alarms)",
        "by_origin",
        ["real_v1 subset", "new in v2"],
        fpr,
    )
    md += [
        "",
        "## Tuning vs held-out",
        "",
        "| run | split | cases | bugs | TP | FP | P | R | F1 | FPR |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        for s, o in sorted(r["splits"].items()):
            md.append(
                f"| {r['label']} | {s} | {o['cases']} | {o['bugs']} | {o['tp']} | {o['fp']} | "
                f"{pct(o['precision'])} | {pct(o['recall'])} | {num(o['f1'])} | {pct(o['fpr_clean_prs'])} |"
            )
    md += [
        "",
        "## Cost by stage (USD per review)",
        "",
        "| run | stage | calls | prompt tokens | completion tokens | USD/review | share |",
        "|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        n = r["overall"]["cases"]
        for s, c in (r.get("cost_by_stage") or {}).items():
            md.append(
                f"| {r['label']} | {s} | {c['calls']} | {c['prompt_tokens']} | "
                f"{c['completion_tokens']} | {c['cost_usd'] / n:.5f} | {pct(c['share'])} |"
            )
    variants: dict[str, list[dict]] = {}
    for r in rows:
        variants.setdefault(r.get("variant") or r["label"], []).append(r)
    md += [
        "",
        "## Run-to-run variance",
        "",
        "| configuration | runs | F1 per run | recall per run | FPR per run |",
        "|---|---|---|---|---|",
    ]
    for name, rs in variants.items():
        if len(rs) > 1:
            md.append(
                f"| {name} | {len(rs)} | "
                + ", ".join(num(x["overall"]["f1"]) for x in rs)
                + " | "
                + ", ".join(pct(x["overall"]["recall"]) for x in rs)
                + " | "
                + ", ".join(pct(x["overall"]["fpr_clean_prs"]) for x in rs)
                + " |"
            )
    md += ["", "## Case lists (for examples)", ""]
    for k, v in examples.items():
        md.append(f"- **{k}** ({len(v)}): " + ", ".join(v))
    md += ["", "## Charts", ""]
    for name in (
        "quality",
        "cost-vs-f1",
        "recall-by-class",
        "recall-by-language",
        "fpr-by-language",
        "cost-by-stage",
    ):
        md.append(f"![{name}](real_v2-{name}.svg)")
    md.append("")
    (OUT / "results.md").write_text("\n".join(md), encoding="utf-8")
    print(f"wrote {OUT}: summary.json, results.md, 6 charts for {len(rows)} runs")


if __name__ == "__main__":
    main()

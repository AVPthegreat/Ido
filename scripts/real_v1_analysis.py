"""Combine the real_v1 benchmark runs into one summary, tables and SVG charts.

    python scripts/real_v1_analysis.py eval/results/real/runs.json

`runs.json` lists the measured runs: [{"label", "json", "config", "what"}], where
`json` is a report written by `ido eval run` and `config` the configuration key
inside it (optional "variant": runs with the same variant are repeats). Writes
eval/results/real/summary.json, results.md and the charts (plain SVG, no
plotting library needed). Every number comes from those reports, except one
clearly labelled sensitivity table: the same posted comments re-scored with
each comment reduced to its FIRST line (so a comment spanning a wide range can
not match a bug just by covering it).
"""

from __future__ import annotations

import json
import math
import sys
from pathlib import Path
from xml.sax.saxutils import escape

OUT = Path(__file__).resolve().parents[1] / "eval" / "results" / "real"
SERIES = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
SURFACE, INK, INK2, GRID = "#fcfcfb", "#0b0b0b", "#52514e", "#e4e3df"
FONT = "font-family='system-ui, -apple-system, Segoe UI, sans-serif'"


def pct(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.0%}"


def num(v: float | None, fmt: str = "{:.3f}") -> str:
    return "n/a" if v is None else fmt.format(v)


DATASET = Path(__file__).resolve().parents[1] / "eval" / "datasets" / "real_v1" / "cases"


def start_line_rescore(row: dict) -> dict:
    """P/R/F1 when every posted comment is reduced to its first line."""
    from ido.bench.metrics import match

    tp = posted = bugs = 0
    for case in row["cases"]:
        gt = json.loads((DATASET / f"{case['case_id']}.json").read_text())["ground_truth"]
        points = [{**f, "line_end": f["line_start"]} for f in case["posted"]]
        tp += len(match(gt, points))
        posted += len(points)
        bugs += len(gt)
    p = tp / posted if posted else None
    r = tp / bugs if bugs else None
    f1 = 2 * p * r / (p + r) if p and r else 0.0
    return {"tp": tp, "posted": posted, "bugs": bugs, "precision": p, "recall": r, "f1": f1}


def load(runs: list[dict]) -> list[dict]:
    rows = []
    for run in runs:
        payload = json.loads(Path(run["json"]).read_text())
        cfg = payload["configs"][run["config"]]
        rows.append({**run, "routing": cfg.get("routing"), "model": cfg.get("model"), **cfg})
    return rows


def _svg(width: int, height: int, title: str, body: list[str]) -> str:
    return "\n".join(
        [
            f"<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{height}' "
            f"viewBox='0 0 {width} {height}' role='img' aria-label='{escape(title)}'>",
            f"<title>{escape(title)}</title>",
            f"<rect width='100%' height='100%' fill='{SURFACE}'/>",
            f"<text x='16' y='26' {FONT} font-size='15' font-weight='600' fill='{INK}'>"
            f"{escape(title)}</text>",
            *body,
            "</svg>",
        ]
    )


def grouped_bars(
    title: str, groups: list[str], series: list[str], values: list[list[float | None]], path: Path
) -> None:
    """values[g][s] in 0..1. One bar group per entry of `groups`."""
    left, top, plot_h, bar, gap = 64, 70, 240, 14, 2
    group_w = len(series) * (bar + gap) + 26
    width = max(560, left + len(groups) * group_w + 24)
    height = top + plot_h + 96
    body = []
    x = 16
    for i, name in enumerate(series):  # legend, one row above the plot
        body.append(f"<rect x='{x}' y='40' width='10' height='10' rx='2' fill='{SERIES[i]}'/>")
        body.append(
            f"<text x='{x + 15}' y='49' {FONT} font-size='12' fill='{INK2}'>{escape(name)}</text>"
        )
        x += 15 + 7 * len(name) + 22
    width = max(width, x + 16)
    for t in range(0, 101, 25):
        y = top + plot_h - plot_h * t / 100
        body.append(f"<line x1='{left}' x2='{width - 16}' y1='{y}' y2='{y}' stroke='{GRID}'/>")
        body.append(
            f"<text x='{left - 8}' y='{y + 4}' {FONT} font-size='11' fill='{INK2}' "
            f"text-anchor='end'>{t}%</text>"
        )
    for g, gname in enumerate(groups):
        gx = left + 14 + g * group_w
        for s, sname in enumerate(series):
            v = values[g][s]
            x = gx + s * (bar + gap)
            if v is None:
                continue
            h = max(1.0, plot_h * v)
            y = top + plot_h - h
            body.append(
                f"<path d='M{x},{top + plot_h} V{y + 4} q0,-4 4,-4 h{bar - 8} q4,0 4,4 "
                f"V{top + plot_h} Z' fill='{SERIES[s]}'><title>{escape(gname)} - "
                f"{escape(sname)}: {v:.0%}</title></path>"
            )
        cx = gx + len(series) * (bar + gap) / 2
        body.append(
            f"<text x='{cx}' y='{top + plot_h + 16}' {FONT} font-size='11' fill='{INK}' "
            f"text-anchor='end' transform='rotate(-30 {cx} {top + plot_h + 16})'>"
            f"{escape(gname)}</text>"
        )
    path.write_text(_svg(width, height, title, body) + "\n", encoding="utf-8")


def scatter_cost_f1(rows: list[dict], path: Path) -> None:
    pts = [
        (r["label"], r["overall"]["cost_usd_per_review"], r["overall"]["f1"])
        for r in rows
        if r["overall"]["cost_usd_per_review"] and r["overall"]["f1"] is not None
    ]
    left, top, w, h = 70, 50, 560, 300
    width, height = left + w + 200, top + h + 60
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
        body.append(f"<line x1='{left}' x2='{left + w}' y1='{y}' y2='{y}' stroke='{GRID}'/>")
        body.append(
            f"<text x='{left - 8}' y='{y + 4}' {FONT} font-size='11' fill='{INK2}' "
            f"text-anchor='end'>{t / 100:.2f}</text>"
        )
    for e in range(lo, hi + 1):
        x = px(10**e)
        body.append(f"<line x1='{x}' x2='{x}' y1='{top}' y2='{top + h}' stroke='{GRID}'/>")
        body.append(
            f"<text x='{x}' y='{top + h + 18}' {FONT} font-size='11' fill='{INK2}' "
            f"text-anchor='middle'>${10**e:g}</text>"
        )
    body.append(
        f"<text x='{left + w / 2}' y='{top + h + 40}' {FONT} font-size='12' fill='{INK2}' "
        f"text-anchor='middle'>USD per review (log scale)</text>"
    )
    body.append(
        f"<text x='18' y='{top + h / 2}' {FONT} font-size='12' fill='{INK2}' "
        f"transform='rotate(-90 18 {top + h / 2})' text-anchor='middle'>F1</text>"
    )
    for i, (label, cost, f1) in enumerate(pts):
        color = SERIES[i % len(SERIES)]
        body.append(
            f"<circle cx='{px(cost):.1f}' cy='{py(f1):.1f}' r='6' fill='{color}' "
            f"stroke='{SURFACE}' stroke-width='2'><title>{escape(label)}: F1 {f1:.3f}, "
            f"${cost:.4f}/review</title></circle>"
        )
        ly = top + 10 + i * 20
        body.append(f"<circle cx='{left + w + 22}' cy='{ly}' r='5' fill='{color}'/>")
        body.append(
            f"<text x='{left + w + 32}' y='{ly + 4}' {FONT} font-size='12' fill='{INK}'>"
            f"{escape(label)}</text>"
        )
    path.write_text(
        _svg(width, height, "Cost per review vs F1 (real_v1, all 87 cases)", body) + "\n",
        encoding="utf-8",
    )


def stage_bars(rows: list[dict], path: Path) -> None:
    """Horizontal stacked bars: USD per review by pipeline stage, per config."""
    rows = [r for r in rows if r.get("cost_by_stage")]
    stages = sorted({s for r in rows for s in r["cost_by_stage"]})
    stages.sort(key=lambda s: -sum(r["cost_by_stage"].get(s, {}).get("cost_usd", 0) for r in rows))
    shown = stages[:7]
    left, top, bar_h, gap, w = 170, 40 + 22 * math.ceil(len(shown) / 4), 22, 12, 520
    per_review = [
        {
            s: r["cost_by_stage"].get(s, {}).get("cost_usd", 0) / r["overall"]["cases"]
            for s in stages
        }
        for r in rows
    ]
    vmax = max(sum(p.values()) for p in per_review) or 1
    height = top + len(rows) * (bar_h + gap) + 40
    body = []
    for i, s in enumerate(shown):
        x, y = 16 + (i % 4) * 160, 40 + (i // 4) * 22
        body.append(f"<rect x='{x}' y='{y}' width='10' height='10' rx='2' fill='{SERIES[i]}'/>")
        body.append(
            f"<text x='{x + 15}' y='{y + 9}' {FONT} font-size='12' fill='{INK2}'>{escape(s)}</text>"
        )
    for j, (r, p) in enumerate(zip(rows, per_review, strict=True)):
        y = top + j * (bar_h + gap)
        body.append(
            f"<text x='{left - 8}' y='{y + 15}' {FONT} font-size='12' fill='{INK}' "
            f"text-anchor='end'>{escape(r['label'])}</text>"
        )
        x = float(left)
        for i, s in enumerate(shown + [x for x in stages if x not in shown]):
            v = p.get(s, 0)
            if v <= 0:
                continue
            seg = w * v / vmax
            color = SERIES[i] if i < len(shown) else GRID
            body.append(
                f"<rect x='{x:.1f}' y='{y}' width='{max(seg - 2, 1):.1f}' height='{bar_h}' "
                f"fill='{color}'><title>{escape(r['label'])} - {escape(s)}: "
                f"${v:.5f}/review</title></rect>"
            )
            x += seg
        total = sum(p.values())
        body.append(
            f"<text x='{x + 6:.1f}' y='{y + 15}' {FONT} font-size='12' fill='{INK2}'>"
            f"${total:.4f}</text>"
        )
    path.write_text(
        _svg(left + w + 110, height, "Where the money goes: USD per review by stage", body) + "\n",
        encoding="utf-8",
    )


def main() -> None:
    runs = json.loads(Path(sys.argv[1]).read_text())
    rows = load(runs)
    for r in rows:
        r["start_line"] = start_line_rescore(r)
    OUT.mkdir(parents=True, exist_ok=True)
    labels = [r["label"] for r in rows]
    grouped_bars(
        "Precision, recall, F1 on real-world PRs (real_v1, all cases)",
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
        OUT / "real_v1-quality.svg",
    )
    grouped_bars(
        "Recall by bug class (security / logic / quality)",
        labels,
        ["security", "logic", "quality"],
        [[r["by_area"][a]["recall"] for a in ("security", "logic", "quality")] for r in rows],
        OUT / "real_v1-recall-by-class.svg",
    )
    langs = sorted({lang for r in rows for lang in r["by_language"]})
    grouped_bars(
        "Recall by language",
        labels,
        langs,
        [[r["by_language"].get(lang, {}).get("recall") for lang in langs] for r in rows],
        OUT / "real_v1-recall-by-language.svg",
    )
    scatter_cost_f1(rows, OUT / "real_v1-cost-vs-f1.svg")
    stage_bars(rows, OUT / "real_v1-cost-by-stage.svg")

    summary = {
        "dataset": "real_v1",
        "runs": [
            {
                k: r.get(k)
                for k in (
                    "label",
                    "config",
                    "what",
                    "json",
                    "model",
                    "routing",
                    "overall",
                    "splits",
                    "by_area",
                    "by_language",
                    "by_project",
                    "cost_by_stage",
                    "by_agent",
                    "start_line",
                    "variant",
                )
            }
            for r in rows
        ],
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")

    md = [
        "# real_v1 results (generated by scripts/real_v1_analysis.py)",
        "",
        "## Headline (all cases)",
        "",
        "| run | what | P | R | F1 | FPR clean PRs | false discovery | line grounding | p50 s | p95 s | USD/review | USD per true bug | errors |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for r in rows:
        o = r["overall"]
        md.append(
            f"| {r['label']} | {r['what']} | {pct(o['precision'])} | {pct(o['recall'])} | "
            f"{num(o['f1'])} | {pct(o['fpr_clean_prs'])} | {pct(o['false_discovery'])} | "
            f"{pct(o['line_grounding'])} | {num(o['latency_ms_p50'] and o['latency_ms_p50'] / 1000, '{:.1f}')} | "
            f"{num(o['latency_ms_p95'] and o['latency_ms_p95'] / 1000, '{:.1f}')} | "
            f"{num(o['cost_usd_per_review'], '{:.4f}')} | {num(o.get('cost_usd_per_true_bug'), '{:.4f}')} | {o['errors']} |"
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
        "## Recall by bug class and language",
        "",
        "| run | security | logic | quality | " + " | ".join(langs) + " |",
        "|---|---|---|---|" + "---|" * len(langs),
    ]
    for r in rows:
        cells = [
            f"{r['by_area'][a]['caught']}/{r['by_area'][a]['bugs']}"
            for a in ("security", "logic", "quality")
        ]
        cells += [
            f"{r['by_language'][lang]['caught']}/{r['by_language'][lang]['bugs']}"
            if lang in r["by_language"]
            else "-"
            for lang in langs
        ]
        md.append(f"| {r['label']} | " + " | ".join(cells) + " |")
    md += [
        "",
        "## False alarms on clean PRs, by language",
        "",
        "| run | " + " | ".join(langs) + " |",
        "|---|" + "---|" * len(langs),
    ]
    for r in rows:
        md.append(
            f"| {r['label']} | "
            + " | ".join(
                f"{r['by_language'][lang]['flagged']}/{r['by_language'][lang]['clean_prs']}"
                for lang in langs
            )
            + " |"
        )
    projects = sorted({p for r in rows for p in r["by_project"]})
    md += [
        "",
        "## Recall by project (caught/bugs; clean PRs flagged/clean)",
        "",
        "| project | " + " | ".join(labels) + " |",
        "|---|" + "---|" * len(labels),
    ]
    for p in projects:
        cells = []
        for r in rows:
            row = r["by_project"].get(p)
            cells.append(
                "-"
                if row is None
                else f"{row['caught']}/{row['bugs']}; {row['flagged']}/{row['clean_prs']}"
            )
        md.append(f"| {p} | " + " | ".join(cells) + " |")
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
                f"| {r['label']} | {s} | {c['calls']} | {c['prompt_tokens']} | {c['completion_tokens']} | "
                f"{c['cost_usd'] / n:.5f} | {pct(c['share'])} |"
            )
    md += [
        "",
        "## Sensitivity: comments scored by their first line only",
        "",
        "Same comments, but a comment's line range is cut to its first line before matching.",
        "A reviewer that marks wide ranges loses the matches it got only by covering a bug.",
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
    variants: dict[str, list[dict]] = {}
    for r in rows:
        variants.setdefault(r.get("variant") or r["label"], []).append(r)
    md += [
        "",
        "## Run-to-run variance (repeats of the same configuration)",
        "",
        "| configuration | runs | F1 per run | recall per run | USD/review per run |",
        "|---|---|---|---|---|",
    ]
    for name, rs in variants.items():
        if len(rs) < 2:
            continue
        md.append(
            f"| {name} | {len(rs)} | "
            + ", ".join(num(x["overall"]["f1"]) for x in rs)
            + " | "
            + ", ".join(pct(x["overall"]["recall"]) for x in rs)
            + " | "
            + ", ".join(num(x["overall"]["cost_usd_per_review"], "{:.4f}") for x in rs)
            + " |"
        )
    md += [
        "",
        "## Charts",
        "",
        "![quality](real_v1-quality.svg)",
        "![cost vs F1](real_v1-cost-vs-f1.svg)",
        "![recall by class](real_v1-recall-by-class.svg)",
        "![recall by language](real_v1-recall-by-language.svg)",
        "![cost by stage](real_v1-cost-by-stage.svg)",
        "",
    ]
    (OUT / "results.md").write_text("\n".join(md), encoding="utf-8")
    print(f"wrote {OUT}/summary.json, results.md and 5 charts for {len(rows)} runs")


if __name__ == "__main__":
    main()

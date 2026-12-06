"""Benchmark reports: JSON (full), Markdown (human), SVG charts, latest.json.

latest.json is the file the dashboard and `GET /api/eval/bench/latest`
read. It holds the newest MEASURED summary per configuration. Fake-provider
runs are written as dated files but never enter latest.json.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path
from xml.sax.saxutils import escape

FAKE_BANNER = (
    "> **FAKE PROVIDER: plumbing check, not a measurement.** LLM configurations in this file "
    "ran on `BenchFakeLLM`, which echoes the static signal scanner. Their numbers say the "
    "pipeline, scoring and reports work end to end; they say nothing about review quality."
)


def _fmt(v: float | None, pct: bool = True) -> str:
    if v is None:
        return "n/a"
    return f"{v:.0%}" if pct else f"{v:g}"


def _fmt_ci(stat: dict, digits: int | None = None) -> str:
    """'81.2% (79.0%-83.4%)' for a share, or '0.812 (0.790-0.834)' with `digits`,
    for a mean_ci() result."""
    if stat.get("mean") is None:
        return "n/a"

    def one(x: float) -> str:
        return f"{x:.{digits}f}" if digits is not None else f"{x:.1%}"

    ci = stat.get("ci95")
    return f"{one(stat['mean'])} ({one(ci[0])}-{one(ci[1])})" if ci else one(stat["mean"])


def _status(t: dict) -> str:
    return {True: "met", False: "NOT met", None: "n/a"}[t["met"]]


def render_markdown(payload: dict, chart_names: list[str]) -> str:
    configs = payload["configs"]
    fake = any(not c["measurement"] for c in configs.values())
    lines = [
        f"# Benchmark: {payload['dataset']} ({payload['split']}) - {payload['started_at']}",
        "",
        f"- bench `{payload['bench_version']}` · ido `{payload['ido_version']}` · "
        f"cases `{payload['cases']}` · llm `{payload['llm']}` · model `{payload['model']}`",
        "- Definitions: see `ido/bench/metrics.py` (match = same file, within +-2 lines; "
        "FPR = share of bug-free PRs that got any comment).",
    ]
    if fake:
        lines += ["", FAKE_BANNER]
    lines += [
        "",
        "## Headline (all cases in this run)",
        "",
        "| config | provider | precision | recall | F1 (>=0.75) | FPR clean PRs (<=15%) | "
        "false discovery | line grounding (>=98%) | evidence grounding | p50 ms | p95 ms | "
        "USD/review | tokens/review |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for name, c in configs.items():
        o = c["overall"]
        lines.append(
            f"| {name} | {c['provider']} | {_fmt(o['precision'])} | {_fmt(o['recall'])} | "
            f"{_fmt(o['f1'], False)} ({_status(o['targets']['f1'])}) | "
            f"{_fmt(o['fpr_clean_prs'])} ({_status(o['targets']['fpr_clean_prs'])}) | "
            f"{_fmt(o['false_discovery'])} | "
            f"{_fmt(o['line_grounding'])} ({_status(o['targets']['line_grounding'])}) | "
            f"{_fmt(o['evidence_grounding'])} | {_fmt(o['latency_ms_p50'], False)} | "
            f"{_fmt(o['latency_ms_p95'], False)} | {_fmt(o['cost_usd_per_review'], False)} | "
            f"{o['tokens_per_review']} |"
        )
    proved = {n: c for n, c in configs.items() if c["overall"].get("proof_attempted")}
    if proved:
        lines += [
            "",
            "## Proof-carrying findings",
            "",
            "A PROVEN comment carries a test that failed on the PR head in Ido's sandbox. "
            "Proven precision = proven comments that match a known bug / proven comments; "
            "proven share = proven / all posted comments (checkable with one command).",
            "",
            "| config | posted | proof attempted | proven | proven TP | proven precision | "
            "proven share |",
            "|---|---|---|---|---|---|---|",
        ]
        for name, c in proved.items():
            o = c["overall"]
            lines.append(
                f"| {name} | {o['posted']} | {o['proof_attempted']} | {o['proven']} | "
                f"{o['proven_tp']} | {_fmt(o['proven_precision'])} | {_fmt(o['proven_share'])} |"
            )
    repeated = {n: c for n, c in configs.items() if c.get("repeat_stats")}
    if repeated:
        lines += [
            "",
            "## Repeat runs: mean and 95% CI across runs",
            "",
            "Each configuration reviewed every case several times. The tables above and below "
            "show run 1; here is the mean of the run-level values with a 95% confidence "
            "interval (Student t, run-to-run noise only).",
            "",
            "| config | runs | split | precision | recall | F1 | FPR clean PRs | USD/review |",
            "|---|---|---|---|---|---|---|---|",
        ]
        for name, c in repeated.items():
            stats = c["repeat_stats"]
            for split, row in [("all", stats["overall"]), *stats["splits"].items()]:
                cells = [
                    _fmt_ci(row["precision"]),
                    _fmt_ci(row["recall"]),
                    _fmt_ci(row["f1"], 3),
                    _fmt_ci(row["fpr_clean_prs"]),
                    _fmt_ci(row["cost_usd_per_review"], 4),
                ]
                lines.append(f"| {name} | {stats['runs']} | {split} | " + " | ".join(cells) + " |")
    lines += ["", "## Tuning vs held-out", "", "| config | split | cases | P | R | F1 | FPR |"]
    lines.append("|---|---|---|---|---|---|---|")
    for name, c in configs.items():
        for split, s in c["splits"].items():
            lines.append(
                f"| {name} | {split} | {s['cases']} | {_fmt(s['precision'])} | "
                f"{_fmt(s['recall'])} | {_fmt(s['f1'], False)} | {_fmt(s['fpr_clean_prs'])} |"
            )
    lines += ["", "## Recall by spec area", "", "| config | security | logic | quality |"]
    lines.append("|---|---|---|---|")
    for name, c in configs.items():
        a = c["by_area"]
        cells = [
            f"{a[k]['caught']}/{a[k]['bugs']} ({_fmt(a[k]['recall'])})"
            for k in ("security", "logic", "quality")
        ]
        lines.append(f"| {name} | " + " | ".join(cells) + " |")
    lines += ["", "## Posted comments by agent / source", "", "| config | agent | posted | TP |"]
    lines[-1] += " precision |"
    lines.append("|---|---|---|---|---|")
    for name, c in configs.items():
        for agent, row in c["by_agent"].items():
            lines.append(
                f"| {name} | {agent} | {row['posted']} | {row['tp']} | {_fmt(row['precision'])} |"
            )
    if chart_names:
        lines += ["", "## Charts", ""] + [f"![{n}]({n})" for n in chart_names]
    lines += [
        "",
        "## Per case",
        "",
        "| config | case | split | bugs | TP | FP | FN | ms | error |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for name, c in configs.items():
        for r in c["cases"]:
            lines.append(
                f"| {name} | {r['case_id']} | {r['split']} | {r['bugs']} | {r['tp']} | "
                f"{r['fp']} | {r['fn']} | {r['latency_ms']} | {r['error'] or ''} |"
            )
    return "\n".join(lines) + "\n"


# --- SVG charts (static; native <title> tooltips; light + dark via media query) ---

_SERIES = [("precision", "#2a78d6", "#3987e5"), ("recall", "#eb6834", "#d95926")]
_SERIES.append(("f1", "#1baf7a", "#199e70"))


def svg_quality_chart(payload: dict, title: str) -> str:
    configs = list(payload["configs"].items())
    width, height = 120 + 150 * len(configs), 320
    left, top, plot_h = 56, 56, 200
    bar_w, gap = 30, 2
    style = (
        "<style>"
        ".bg{fill:#fcfcfb}.ink{fill:#0b0b0b}.ink2{fill:#52514e}.grid{stroke:#e4e3df}"
        ".target{stroke:#52514e}"
        + "".join(f".s{i}{{fill:{lc}}}" for i, (_, lc, _dc) in enumerate(_SERIES))
        + "@media (prefers-color-scheme: dark){.bg{fill:#1a1a19}.ink{fill:#f0efec}"
        ".ink2{fill:#c3c2b7}.grid{stroke:#3a3936}.target{stroke:#c3c2b7}"
        + "".join(f".s{i}{{fill:{dc}}}" for i, (_, _lc, dc) in enumerate(_SERIES))
        + "}</style>"
    )
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
        f'viewBox="0 0 {width} {height}" role="img" aria-label="{escape(title)}">',
        style,
        f'<rect class="bg" width="{width}" height="{height}"/>',
        f'<text class="ink" x="16" y="24" font-family="sans-serif" font-size="15" '
        f'font-weight="600">{escape(title)}</text>',
    ]
    for i, (name, _, _) in enumerate(_SERIES):
        x = 16 + i * 110
        parts.append(f'<rect class="s{i}" x="{x}" y="36" width="10" height="10" rx="2"/>')
        parts.append(
            f'<text class="ink2" x="{x + 14}" y="45" font-family="sans-serif" '
            f'font-size="12">{name}</text>'
        )
    base = top + plot_h
    for tick in (0, 0.25, 0.5, 0.75, 1.0):
        y = base - tick * plot_h
        parts.append(
            f'<line class="grid" x1="{left}" x2="{width - 16}" y1="{y}" y2="{y}" stroke-width="1"/>'
        )
        parts.append(
            f'<text class="ink2" x="{left - 8}" y="{y + 4}" text-anchor="end" '
            f'font-family="sans-serif" font-size="11">{tick:.0%}</text>'
        )
    y75 = base - 0.75 * plot_h
    parts.append(
        f'<line class="target" x1="{left}" x2="{width - 16}" y1="{y75}" y2="{y75}" '
        'stroke-width="1.5" stroke-dasharray="5 4"/>'
    )
    parts.append(
        f'<text class="ink2" x="{width - 16}" y="{y75 - 5}" text-anchor="end" '
        'font-family="sans-serif" font-size="11">F1 target 0.75</text>'
    )
    for ci, (name, c) in enumerate(configs):
        x0 = left + 24 + ci * 150
        o = c["overall"]
        for si, (metric, _, _) in enumerate(_SERIES):
            v = o.get(metric) or 0.0
            h = max(0.0, v * plot_h)
            x = x0 + si * (bar_w + gap)
            label = f"{name} {metric}: {v:.0%}"
            parts.append(
                f'<path class="s{si}" d="M{x},{base} v{-max(h - 4, 0)} q0,-4 4,-4 h{bar_w - 8} '
                f'q4,0 4,4 v{max(h - 4, 0)} z"><title>{escape(label)}</title></path>'
                if h >= 4
                else f'<rect class="s{si}" x="{x}" y="{base - h}" width="{bar_w}" '
                f'height="{h}"><title>{escape(label)}</title></rect>'
            )
        tag = "" if c["measurement"] else " (fake)"
        parts.append(
            f'<text class="ink" x="{x0 + 1.5 * bar_w}" y="{base + 18}" text-anchor="middle" '
            f'font-family="sans-serif" font-size="12">{escape(name + tag)}</text>'
        )
        parts.append(
            f'<text class="ink2" x="{x0 + 1.5 * bar_w}" y="{base + 34}" text-anchor="middle" '
            f'font-family="sans-serif" font-size="11">F1 {_fmt(o.get("f1"), False)}</text>'
        )
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def write_reports(payload: dict, out_dir: Path) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    measured_only = all(c["measurement"] for c in payload["configs"].values())
    tag = "measured" if measured_only else "FAKE"
    base = f"{stamp}-{payload['dataset']}-{payload['split']}-{tag}"
    chart = f"{base}-quality.svg"
    title = f"{payload['dataset']} ({payload['split']}): precision, recall, F1"
    (out_dir / chart).write_text(svg_quality_chart(payload, title), encoding="utf-8")
    json_path = out_dir / f"{base}.json"
    md_path = out_dir / f"{base}.md"
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    md_path.write_text(render_markdown(payload, [chart]), encoding="utf-8")
    latest = update_latest(payload, out_dir, json_path.name)
    return {
        "json": str(json_path),
        "markdown": str(md_path),
        "chart": str(out_dir / chart),
        "latest": str(latest) if latest else None,
    }


def update_latest(payload: dict, out_dir: Path, report_file: str) -> Path | None:
    # trivial baselines are a floor for reading a dataset, not a reviewer
    measured = {
        k: v
        for k, v in payload["configs"].items()
        if v["measurement"] and k not in ("first-file", "smallest-file")
    }
    if not measured:
        return None
    path = out_dir / "latest.json"
    current: dict = {}
    if path.is_file():
        current = json.loads(path.read_text(encoding="utf-8"))
    configs = current.get("configs", {})
    for name, c in measured.items():
        configs[name] = {
            "provider": c["provider"],
            "model": c["model"],
            "dataset": payload["dataset"],
            "split": payload["split"],
            "cases": payload["cases"],
            "run_at": payload["started_at"],
            "report": report_file,
            "overall": c["overall"],
            "splits": c["splits"],
            "by_area": c["by_area"],
            "by_agent": c["by_agent"],
        }
    latest = {
        "schema": 1,
        "updated_at": payload["finished_at"],
        "note": (
            "Measured results only (LLM-free configs, or LLM configs run with --llm real). "
            "A config absent here has not been measured yet."
        ),
        "configs": dict(sorted(configs.items())),
    }
    path.write_text(json.dumps(latest, indent=2) + "\n", encoding="utf-8")
    return path

"""Score AI pull-request reviewers head to head on the real_v1 cases, from their GitHub comments.

    python scripts/h2h_score.py extract RAW_DIR [TRIGGERS_JSON]   # raw API dumps -> comments.json
    python scripts/h2h_score.py score                              # comments.json -> results

Every real_v1 case was opened as one pull request on the public repository
AVPthegreat/ido-benchmark (`main` holds the base excerpt under `cases/<case_id>/`, branch
`case/<case_id>` the head excerpt; the PR title is the dataset's neutral `Update <file>`, the body
empty). Each installed review app reviewed the PRs with its default settings. `extract` keeps,
per PR and per app, the inline review comments (path, lines, side, time, start of the body), the
review and summary-comment metadata and whether the app actually reviewed the PR (or only posted
a rate-limit / quota / skip note). `score` maps every inline comment back to the case file
(`cases/<case_id>/` prefix removed) and scores it with Ido's own benchmark matcher
(`ido.bench.metrics`: a comment counts when it is within 2 lines of a labelled bug location),
plus the stricter first-line re-scoring used for real_v1.

Rules (the same for every tool):
- Only inline comments anchored to a line are scored. Review bodies and summary comments are
  counted separately ("summary-only remarks") and never scored: they carry no line anchor.
- A comment on the LEFT (removed, base) side is moved to the head line where the removed code
  sat, so a "you deleted this check" comment can match the label of a missing check.
- Replies inside a thread (in_reply_to_id) are not new findings and are skipped.
- A PR the tool did not review (rate limit, quota, skip) counts as reviewed = no; "all PRs"
  figures count its bugs as missed, "reviewed PRs" figures leave it out, and the "common"
  figures use only the PRs every measured tool reviewed (the fairest comparison).
- Time to first review: PR creation (or, for a review re-requested after a rate limit, the
  request comment) to the tool's first review object or inline comment; a tool that posted no
  review object is timed by the last update of its summary comment.
"""

from __future__ import annotations

import datetime as dt
import glob
import json
import os
import re
import statistics
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from real_v1_analysis import INK, INK2, SERIES, _svg, escape, grouped_bars  # noqa: E402

from ido.bench.metrics import (  # noqa: E402
    CaseResult,
    aggregate,
    breakdown_by,
    breakdown_by_area,
    score_case,
)

DATASET = ROOT / "eval" / "datasets" / "real_v1" / "cases"
OUT = ROOT / "eval" / "results" / "h2h"
TOOLS = {
    "ido-review-g66[bot]": "Ido",
    "coderabbitai[bot]": "CodeRabbit",
    "copilot-pull-request-reviewer[bot]": "GitHub Copilot",
    "gemini-code-assist[bot]": "Gemini Code Assist",
}


def _ts(s: str) -> dt.datetime:
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def _not_reviewed_note(login: str, body: str) -> str | None:
    """Why a tool's post is not a review (None = it is a review / summary)."""
    if login == "coderabbitai[bot]":
        if "rate limited by coderabbit.ai" in body or "Review limit reached" in body:
            return "rate limited (free OSS plan: about 1 review per hour)"
        if "Review skipped" in body:
            return "review skipped"
        if "review in progress by coderabbit.ai" in body:
            return "still in progress"
        if "auto-generated reply by CodeRabbit" in body:
            return "command reply"
    if login == "copilot-pull-request-reviewer[bot]" and "unable to review" in body:
        return "unable to review (insufficient quota)"
    if login == "ido-review-g66[bot]" and re.search(
        r"was skipped|budget|static analysis only", body[:600], re.I
    ):
        return "AI review skipped (limit or budget)"
    return None


def old_to_new(patch: str, old_line: int) -> int | None:
    """Head-side line where a base (LEFT) line sat: itself if context, else the next head line."""
    o = n = 0
    for ln in patch.splitlines():
        m = re.match(r"@@ -(\d+)(?:,\d+)? \+(\d+)", ln)
        if m:
            o, n = int(m.group(1)), int(m.group(2))
            continue
        if ln.startswith("-"):
            if o == old_line:
                return max(1, n)
            o += 1
        elif ln.startswith("+"):
            n += 1
        else:
            if o == old_line:
                return n
            o += 1
            n += 1
    return None


def extract(raw_dir: str, triggers_path: str | None) -> None:
    triggers: dict[int, list[dict]] = {}
    if triggers_path and os.path.exists(triggers_path):
        for e in json.loads(Path(triggers_path).read_text()):
            triggers.setdefault(e["pr"], []).append(e)
    out = []
    for f in sorted(glob.glob(os.path.join(raw_dir, "*.json"))):
        raw = json.loads(Path(f).read_text())
        cid = raw["case_id"]
        pr = {
            "case_id": cid,
            "pr": raw["pr"],
            "created_at": raw["pull"]["created_at"],
            "fetched_at": raw["fetched_at"],
            "rerequests": [
                {k: e.get(k) for k in ("triggered_at", "status", "cmd")}
                for e in triggers.get(raw["pr"], [])
            ],
            "tools": {},
        }
        logins = {
            x["user"]["login"]
            for k in ("reviews", "review_comments", "issue_comments")
            for x in raw[k]
            if x["user"]["login"] in TOOLS
        }
        for login in sorted(logins):
            inline = [
                {
                    "path": c["path"],
                    "line": c.get("line"),
                    "start_line": c.get("start_line"),
                    "original_line": c.get("original_line"),
                    "original_start_line": c.get("original_start_line"),
                    "side": c.get("side"),
                    "subject_type": c.get("subject_type"),
                    "created_at": c["created_at"],
                    "body": (c.get("body") or "")[:600],
                }
                for c in raw["review_comments"]
                if c["user"]["login"] == login and not c.get("in_reply_to_id")
            ]
            posts = [
                {"kind": "review", "at": r.get("submitted_at"), "body": r.get("body") or ""}
                for r in raw["reviews"]
                if r["user"]["login"] == login
            ] + [
                {
                    "kind": "comment",
                    "at": c["created_at"],
                    "updated_at": c["updated_at"],
                    "body": c.get("body") or "",
                }
                for c in raw["issue_comments"]
                if c["user"]["login"] == login
            ]
            notes = [_not_reviewed_note(login, p["body"]) for p in posts]
            real = [p for p, n in zip(posts, notes, strict=True) if n is None and p["body"].strip()]
            reviewed = bool(inline) or bool(real)
            times = [_ts(p["at"]) for p in posts if p["kind"] == "review" and p["at"]]
            times += [_ts(c["created_at"]) for c in inline]
            if not times:
                times = [_ts(p["updated_at"]) for p in real if p["kind"] == "comment"]
            start = _ts(raw["pull"]["created_at"])
            if times:
                asked = [
                    _ts(e["triggered_at"])
                    for e in triggers.get(raw["pr"], [])
                    if login == "coderabbitai[bot]" and _ts(e["triggered_at"]) <= min(times)
                ]
                start = max([start, *asked])
            pr["tools"][TOOLS[login]] = {
                "reviewed": reviewed,
                "not_reviewed_notes": sorted({n for n in notes if n}),
                "first_review_s": round((min(times) - start).total_seconds(), 1)
                if times and reviewed
                else None,
                "inline": inline,
                "summary_posts": [
                    {"kind": p["kind"], "at": p["at"], "chars": len(p["body"])} for p in real
                ],
                "ido_footer": next(
                    (
                        m.group(0)
                        for p in real
                        if login == "ido-review-g66[bot]"
                        for m in [re.search(r"reviewer prompt [^\n*]*", p["body"])]
                        if m
                    ),
                    None,
                ),
            }
        out.append(pr)
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "comments.json").write_text(json.dumps(out, indent=1) + "\n")
    print(f"{len(out)} PRs -> {OUT / 'comments.json'}")


def _posted(case: dict, tool: dict, strict: bool) -> tuple[list[dict], int, int]:
    prefix = f"cases/{case['case_id']}/"
    patches = {f["filename"]: f.get("patch") or "" for f in case["files"]}
    posted, left, unplaced = [], 0, 0
    for c in tool["inline"]:
        if not c["path"].startswith(prefix):
            unplaced += 1
            continue
        fp = c["path"][len(prefix) :]
        end = c["line"] or c["original_line"]
        start = c["start_line"] or c["original_start_line"] or end
        if c["subject_type"] == "file" or end is None:
            unplaced += 1
            continue
        if c["side"] == "LEFT":
            left += 1
            e2 = old_to_new(patches.get(fp, ""), end)
            s2 = old_to_new(patches.get(fp, ""), start) or e2
            if e2 is None or s2 is None:
                unplaced += 1
                continue
            start, end = s2, e2
        lo, hi = min(start, end), max(start, end)
        posted.append({"file_path": fp, "line_start": lo, "line_end": lo if strict else hi})
    return posted, left, unplaced


def _metrics(rs: list[CaseResult]) -> dict:
    keep = [
        "cases",
        "bugs",
        "posted",
        "tp",
        "fp",
        "fn",
        "precision",
        "recall",
        "f1",
        "clean_prs",
        "fpr_clean_prs",
        "false_discovery",
        "line_grounding",
    ]
    agg = aggregate(rs)
    return {k: agg[k] for k in keep}


def score() -> dict:
    prs = json.loads((OUT / "comments.json").read_text())
    cases = {p["case_id"]: json.loads((DATASET / f"{p['case_id']}.json").read_text()) for p in prs}
    names = sorted(
        {t for p in prs for t in p["tools"]}, key=lambda n: list(TOOLS.values()).index(n)
    )
    measured = [n for n in names if any(p["tools"].get(n, {}).get("reviewed") for p in prs)]
    common = {
        p["case_id"] for p in prs if all(p["tools"].get(n, {}).get("reviewed") for n in measured)
    }
    summary: dict = {
        "dataset": "real_v1",
        "repository": "AVPthegreat/ido-benchmark",
        "prs": len(prs),
        "opened_first": min(p["created_at"] for p in prs),
        "opened_last": max(p["created_at"] for p in prs),
        "fetched_last": max(p["fetched_at"] for p in prs),
        "tools_seen": names,
        "tools_measured": measured,
        "common_prs": len(common),
        "common_case_ids": sorted(common),
        "tools": {},
    }
    lang = {cid: c["language"] for cid, c in cases.items()}
    for n in names:

        def results(ids: set[str], strict: bool, n: str = n) -> list[CaseResult]:
            out = []
            for p in prs:
                if p["case_id"] not in ids:
                    continue
                c = cases[p["case_id"]]
                tool = p["tools"].get(n, {"inline": [], "reviewed": False})
                posted, _, _ = _posted(c, tool, strict)
                r = CaseResult(
                    case_id=c["case_id"],
                    split=c["split"],
                    group=c["group"],
                    bugs=c["ground_truth"],
                    posted=posted,
                    latency_ms=0.0,
                    cost_usd=None,
                )
                out.append(score_case(r, c["files"]))
            return out

        reviewed = {p["case_id"] for p in prs if p["tools"].get(n, {}).get("reviewed")}
        every = {p["case_id"] for p in prs}
        left = unplaced = inline_n = 0
        for p in prs:
            tool = p["tools"].get(n)
            if tool:
                posted, lft, unp = _posted(cases[p["case_id"]], tool, False)
                left, unplaced, inline_n = (
                    left + lft,
                    unplaced + unp,
                    inline_n + len(tool["inline"]),
                )
        lat = [
            p["tools"][n]["first_review_s"]
            for p in prs
            if p["tools"].get(n, {}).get("first_review_s") is not None
        ]
        notes: dict[str, int] = {}
        for p in prs:
            tool = p["tools"].get(n)
            if tool and not tool["reviewed"]:
                for note in tool["not_reviewed_notes"] or ["no post at all"]:
                    notes[note] = notes.get(note, 0) + 1
            elif not tool:
                notes["no post at all"] = notes.get("no post at all", 0) + 1
        res_all = results(every, False)
        summary["tools"][n] = {
            "prs_reviewed": len(reviewed),
            "not_reviewed": notes,
            "inline_comments": inline_n,
            "inline_left_side_moved": left,
            "inline_unplaced": unplaced,
            "comments_per_reviewed_pr": round(
                sum(
                    len(p["tools"][n]["inline"])
                    for p in prs
                    if p["case_id"] in reviewed and n in p["tools"]
                )
                / len(reviewed),
                2,
            )
            if reviewed
            else None,
            "summary_only_prs": sum(
                1 for p in prs if p["case_id"] in reviewed and not p["tools"][n]["inline"]
            ),
            "first_review_s_p50": round(statistics.median(lat), 1) if lat else None,
            "first_review_s_max": max(lat) if lat else None,
            "all": _metrics(res_all),
            "all_strict": _metrics(results(every, True)),
            "reviewed": _metrics(results(reviewed, False)) if reviewed else None,
            "common": _metrics(results(common, False)) if n in measured else None,
            "common_strict": _metrics(results(common, True)) if n in measured else None,
            "by_area_all": breakdown_by_area(res_all),
            "by_area_common": breakdown_by_area(results(common, False)) if n in measured else None,
            "by_language_all": breakdown_by(res_all, lang),
            "per_case": {
                r.case_id: {
                    "reviewed": r.case_id in reviewed,
                    "bugs": len(r.bugs),
                    "posted": len(r.posted),
                    "tp": r.tp,
                    "fp": r.fp,
                }
                for r in res_all
            },
        }
        ido_cfg = sorted({p["tools"][n].get("ido_footer") for p in prs if n in p["tools"]} - {None})
        if ido_cfg:
            summary["tools"][n]["ido_configs_seen"] = ido_cfg
    (OUT / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    charts(summary)
    write_md(summary)
    for n, t in summary["tools"].items():
        a, c = t["all"], t["common"] or {}
        print(
            f"{n:18s} reviewed {t['prs_reviewed']:2d}/{len(prs)}  all P {a['precision']} "
            f"R {a['recall']} F1 {a['f1']} clean-flagged {a['fpr_clean_prs']}  "
            f"common F1 {c.get('f1')}  p50 {t['first_review_s_p50']}s"
        )
    return summary


def coverage_bars(summary: dict, path: Path) -> None:
    rows = list(summary["tools"].items())
    left, top, bar_h, gap, w = 170, 46, 22, 12, 460
    body = []
    total = summary["prs"]
    for i, (n, t) in enumerate(rows):
        y = top + i * (bar_h + gap)
        share = t["prs_reviewed"] / total
        body.append(
            f"<text x='{left - 10}' y='{y + 15}' font-family='system-ui, sans-serif' "
            f"font-size='12' fill='{INK}' text-anchor='end'>{escape(n)}</text>"
        )
        body.append(
            f"<rect x='{left}' y='{y}' width='{w}' height='{bar_h}' rx='3' fill='#e4e3df'/>"
        )
        body.append(
            f"<rect x='{left}' y='{y}' width='{max(2, w * share):.1f}' height='{bar_h}' rx='3' "
            f"fill='{SERIES[i % len(SERIES)]}'><title>{escape(n)}: {t['prs_reviewed']} of "
            f"{total}</title></rect>"
        )
        body.append(
            f"<text x='{left + w + 8}' y='{y + 15}' font-family='system-ui, sans-serif' "
            f"font-size='12' fill='{INK2}'>{t['prs_reviewed']} / {total}</text>"
        )
    height = top + len(rows) * (bar_h + gap) + 16
    path.write_text(
        _svg(left + w + 80, height, "PRs each tool actually reviewed", body) + "\n",
        encoding="utf-8",
    )


def charts(summary: dict) -> None:
    measured = summary["tools_measured"]
    if not measured:
        return
    vals = [
        [
            summary["tools"][n]["common"][k] if summary["tools"][n]["common"] else None
            for k in ("precision", "recall", "f1")
        ]
        for n in measured
    ]
    grouped_bars(
        f"Head to head on the {summary['common_prs']} PRs every tool reviewed (real_v1)",
        measured,
        ["precision", "recall", "F1"],
        vals,
        OUT / "h2h-quality-common.svg",
    )
    vals = [
        [summary["tools"][n]["all"][k] for k in ("precision", "recall", "f1", "fpr_clean_prs")]
        for n in measured
    ]
    grouped_bars(
        f"All {summary['prs']} PRs (a PR a tool did not review counts as missed)",
        measured,
        ["precision", "recall", "F1", "clean PRs flagged"],
        vals,
        OUT / "h2h-quality-all.svg",
    )
    coverage_bars(summary, OUT / "h2h-coverage.svg")


def _p(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.0%}"


def _f(v: float | None) -> str:
    return "n/a" if v is None else f"{v:.2f}"


def _row(n: str, m: dict | None, t: dict) -> str:
    if not m:
        return f"| {n} | 0 | n/a | n/a | n/a | n/a | n/a | n/a |"
    return (
        f"| {n} | {m['cases']} | {_p(m['precision'])} ({m['tp']}/{m['posted']}) | "
        f"{_p(m['recall'])} ({m['tp']}/{m['bugs']}) | **{_f(m['f1'])}** | "
        f"{_p(m['fpr_clean_prs'])} ({m['clean_prs']} clean) | {_p(m['false_discovery'])} | "
        f"{_p(m['line_grounding'])} |"
    )


def write_md(s: dict) -> None:
    head = (
        "| tool | PRs | precision | recall | F1 | clean PRs flagged | comments not a known bug "
        "| comments on changed lines |\n|---|---|---|---|---|---|---|---|"
    )
    lines = [
        "# Head to head on GitHub: AI pull-request reviewers on real_v1",
        "",
        f"Generated by `scripts/h2h_score.py` from `comments.json`. PRs opened "
        f"{s['opened_first'][:16]} to {s['opened_last'][:16]} UTC on "
        f"`{s['repository']}`; comments fetched up to {s['fetched_last'][:16]} UTC. "
        "Method and limitations: `docs/report/head_to_head.md`.",
        "",
        "## Coverage",
        "",
        "| tool | PRs reviewed | not reviewed (why) | inline comments | per reviewed PR "
        "| reviewed PRs with no inline comment | time to first review p50 (max) |",
        "|---|---|---|---|---|---|---|",
    ]
    for n, t in s["tools"].items():
        why = ", ".join(f"{k}: {v}" for k, v in t["not_reviewed"].items()) or "none"
        lines.append(
            f"| {n} | {t['prs_reviewed']} / {s['prs']} | {why} | {t['inline_comments']} | "
            f"{t['comments_per_reviewed_pr'] if t['comments_per_reviewed_pr'] is not None else 'n/a'} | "
            f"{t['summary_only_prs']} | "
            f"{t['first_review_s_p50'] if t['first_review_s_p50'] is not None else 'n/a'} s "
            f"({t['first_review_s_max'] if t['first_review_s_max'] is not None else 'n/a'} s) |"
        )
    sections = [
        (
            f"## The fair comparison: the {s['common_prs']} PRs every measured tool reviewed",
            "common",
        ),
        ("## Same PRs, every comment cut to its first line (stricter)", "common_strict"),
        (
            f"## All {s['prs']} PRs (a PR a tool did not review counts as all bugs missed)",
            "all",
        ),
        ("## All PRs, first-line scoring", "all_strict"),
        ("## Only the PRs each tool reviewed (different PR sets: do not rank on this)", "reviewed"),
    ]
    notes = {
        "all": "A tool that did not review a PR posted nothing there, so its precision and its "
        "clean-PR false-alarm rate here only reflect the PRs it did review; read those two "
        "columns from the tables of reviewed or common PRs instead.",
        "reviewed": "Each row is over a different set of PRs, so rows are not comparable.",
    }
    for title, key in sections:
        lines += ["", title, ""]
        if key in notes:
            lines += [notes[key], ""]
        lines.append(head)
        for n, t in s["tools"].items():
            if n in s["tools_measured"]:
                lines.append(_row(n, t[key], t))
    lines += [
        "",
        "## Recall by bug class (common PRs)",
        "",
        "| tool | security | logic | quality |",
    ]
    lines.append("|---|---|---|---|")
    for n in s["tools_measured"]:
        a = s["tools"][n]["by_area_common"]
        cells = [f"{a[k]['caught']}/{a[k]['bugs']}" for k in ("security", "logic", "quality")]
        lines.append(f"| {n} | " + " | ".join(cells) + " |")
    lines += ["", "## Per PR (tp / posted inline comments; - = not reviewed)", ""]
    names = s["tools_measured"]
    lines.append("| case | bugs | " + " | ".join(names) + " |")
    lines.append("|---|---|" + "---|" * len(names))
    for cid in sorted(s["tools"][names[0]]["per_case"]) if names else []:
        cells = []
        for n in names:
            c = s["tools"][n]["per_case"][cid]
            cells.append(f"{c['tp']} / {c['posted']}" if c["reviewed"] else "-")
        bugs = s["tools"][names[0]]["per_case"][cid]["bugs"]
        lines.append(f"| {cid} | {bugs} | " + " | ".join(cells) + " |")
    lines += [
        "",
        "Charts: `h2h-quality-common.svg`, `h2h-quality-all.svg`, `h2h-coverage.svg`.",
        "",
    ]
    (OUT / "results.md").write_text("\n".join(lines))


if __name__ == "__main__":
    if sys.argv[1:2] == ["extract"]:
        extract(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
    elif sys.argv[1:2] == ["score"]:
        score()
    else:
        raise SystemExit(__doc__)

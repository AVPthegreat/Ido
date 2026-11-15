"""Human-labelling kit for real_v3: a person confirms or corrects the bug lines.

    python scripts/real_v3_label_kit.py make   [--n 60] [--out F] # write the kit page
    python scripts/real_v3_label_kit.py import answers.json [...] # read a person's answers
    python scripts/real_v3_label_kit.py apply                     # re-apply after a rebuild

Every real_v3 buggy case starts with `label_source: "ai"`: its bug lines are real_v2's
AI-narrowed labels carried into the larger PR. `make` picks a fixed subset (N cases,
spread over languages and splits, seeded; the list is committed as
`label_kit/subset.json`) and writes ONE self-contained HTML page (default
`eval/datasets/real_v3/label_kit/index.html`, about 2.5 MB, generated on demand and
git-ignored), with a sheet per case: what the fix was
about, links to the upstream fix and range, and the PR diff with the AI-proposed bug
lines pre-ticked. The labeller ticks or unticks head lines, picks a verdict
(the AI lines are right / I corrected them / this case is unusable), and presses
"Download answers": the page saves a JSON file. Nothing is sent anywhere.

`import` checks the answers (known case, lines on the new side of the diff), stores
them in `eval/datasets/real_v3/human_labels.json` and rewrites those cases with
`label_source: "human"` (an `unusable` case gets `exclude: true` and is skipped by the
runner). If two people answered the same case and disagree, the case goes back to
`ai` (even if one of them had been imported before) and the conflict is printed. `build_real_v3.py build` re-applies human_labels.json, so a
rebuild never loses a person's work.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ido.review.diffmodel import parse_files  # noqa: E402

DATASET = ROOT / "eval" / "datasets" / "real_v3"
KIT = DATASET / "label_kit"
LABELS = DATASET / "human_labels.json"
VERDICTS = ("confirmed", "edited", "unusable")
SEED = 3
HUNK = re.compile(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@")


def load_cases(dataset: Path = DATASET) -> dict[str, dict]:
    return {
        p.stem: json.loads(p.read_text(encoding="utf-8"))
        for p in sorted((dataset / "cases").glob("*.json"))
    }


def pick_subset(cases: dict[str, dict], n: int, seed: int = SEED) -> list[str]:
    """N buggy cases, round-robin over languages, splits mixed, seeded."""
    by_lang: dict[str, list[str]] = defaultdict(list)
    for cid, c in sorted(cases.items()):
        if c["ground_truth"]:
            by_lang[c["language"]].append(cid)
    rnd = random.Random(seed)
    for ids in by_lang.values():
        rnd.shuffle(ids)
    picked: list[str] = []
    while len(picked) < n and any(by_lang.values()):
        for lang in sorted(by_lang):
            if by_lang[lang] and len(picked) < n:
                picked.append(by_lang[lang].pop())
    return sorted(picked)


# ---------------------------------------------------------------- make


def _diff_rows(case: dict) -> list[dict]:
    """Rows for the sheet: file headers, hunk headers and lines with head numbers."""
    ai = defaultdict(set)
    for gt in case["ground_truth"]:
        for loc in gt["locations"]:
            ai[loc["file_path"]].update(range(loc["line_start"], loc["line_end"] + 1))
    rows: list[dict] = []
    for f in case["files"]:
        path = f["filename"]
        rows.append({"t": "file", "path": path})
        old_no = new_no = 0
        for raw in (f.get("patch") or "").splitlines():
            m = HUNK.match(raw)
            if m:
                old_no, new_no = int(m.group(1)), int(m.group(2))
                rows.append({"t": "hunk", "text": raw})
                continue
            kind, text = raw[:1], raw[1:]
            if kind == "\\":
                continue
            if kind == "-":
                rows.append({"t": "del", "old": old_no, "text": text})
                old_no += 1
                continue
            row = {"t": "add" if kind == "+" else "ctx", "new": new_no, "text": text}
            row.update({"ai": new_no in ai[path], "path": path})
            if kind != "+":
                row["old"] = old_no
                old_no += 1
            rows.append(row)
            new_no += 1
    return rows


def sheet_data(case: dict) -> dict:
    src = case["source"]
    gt = case["ground_truth"][0]
    return {
        "case_id": case["case_id"],
        "language": case["language"],
        "group": case["group"],
        "split": case["split"],
        "changed_lines": case["changed_lines"],
        "files": len(case["files"]),
        "repo": src["repo"],
        "license": src["license"],
        "fix_url": src["fix_commit_url"],
        "advisory": src.get("advisory"),
        "bugfix_pr": src.get("bugfix_pr"),
        "compare_url": src["compare_url"],
        "why": gt["why"],
        "ai_locations": gt["locations"],
        "rows": _diff_rows(case),
    }


PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>real_v3 bug-line check</title>
<style>
:root { --bg:#fbfbfa; --fg:#1d1d1b; --muted:#5f5f5a; --line:#e3e2de; --add:#e6f4ea; --del:#fbe9e7;
  --pick:#fff1c2; --pickbar:#c98a00; --accent:#2457c5; --card:#ffffff; }
@media (prefers-color-scheme: dark) { :root:not([data-theme="light"]) { --bg:#161615; --fg:#ecebe7;
  --muted:#a3a29c; --line:#34332f; --add:#173322; --del:#3a1d1a; --pick:#3d3210; --pickbar:#e5a500;
  --accent:#7aa2ff; --card:#1f1f1d; } }
:root[data-theme="dark"] { --bg:#161615; --fg:#ecebe7; --muted:#a3a29c; --line:#34332f; --add:#173322;
  --del:#3a1d1a; --pick:#3d3210; --pickbar:#e5a500; --accent:#7aa2ff; --card:#1f1f1d; }
* { box-sizing: border-box; }
body { margin:0; background:var(--bg); color:var(--fg); font:15px/1.5 system-ui, sans-serif; }
header, main { max-width: 1100px; margin: 0 auto; padding: 16px; }
h1 { font-size: 20px; margin: 0 0 4px; }
.muted { color: var(--muted); }
.bar { display:flex; flex-wrap:wrap; gap:8px; align-items:center; margin:12px 0; }
select, input[type=text], textarea, button { font: inherit; color: var(--fg); background: var(--card);
  border: 1px solid var(--line); border-radius: 6px; padding: 6px 10px; }
button { cursor:pointer; } button.primary { background: var(--accent); color: #fff; border-color: var(--accent); }
.card { background: var(--card); border:1px solid var(--line); border-radius: 8px; padding: 12px 16px; margin: 12px 0; }
.diff { font: 12.5px/1.45 ui-monospace, SFMono-Regular, Menlo, monospace; border:1px solid var(--line);
  border-radius: 8px; overflow-x: auto; background: var(--card); }
.row { display:grid; grid-template-columns: 26px 52px 52px 1fr; white-space: pre; }
.row label { display: contents; cursor: pointer; }
.row .n { color: var(--muted); text-align: right; padding-right: 8px; user-select: none; }
.row.add { background: var(--add); } .row.del { background: var(--del); }
.row.on { background: var(--pick); box-shadow: inset 4px 0 0 var(--pickbar); }
.row.file { background: var(--line); font-weight: 600; padding: 4px 8px; display:block; white-space: normal; }
.row.hunk { color: var(--muted); display:block; padding: 2px 8px; }
.row input { margin: 3px 0 0 6px; }
fieldset { border: 1px solid var(--line); border-radius: 8px; margin: 12px 0; }
.done { color: #1b8a4b; font-weight: 600; }
@media (max-width: 640px) { .row { grid-template-columns: 26px 40px 40px 1fr; } }
</style>
</head>
<body>
<header>
  <h1>real_v3: check the bug lines</h1>
  <p class="muted">For each case: read what the fix was about, open the fix link if needed, then tick the
  head lines (right-hand numbers) where the bug is. The AI's proposal is already ticked. If the bug is a
  deleted safeguard, tick the head line just before or after the place where it is missing. Your answers
  stay in this browser until you press <b>Download answers</b>; send that file back. Nothing is uploaded.</p>
  <div class="bar">
    <label>Your name <input type="text" id="who" autocomplete="name" placeholder="e.g. Pranjal"></label>
    <label>Case <select id="pick"></select></label>
    <button id="prev" type="button">Previous</button><button id="next" type="button">Next</button>
    <button id="dl" class="primary" type="button">Download answers</button>
    <span id="progress" class="muted" aria-live="polite"></span>
  </div>
</header>
<main id="sheet"></main>
<script id="data" type="application/json">__DATA__</script>
<script>
(function () {
  const CASES = JSON.parse(document.getElementById('data').textContent);
  const KEY = 'ido-real-v3-labels';
  let answers = {};
  try { answers = JSON.parse(localStorage.getItem(KEY) || '{}') || {}; } catch (e) { answers = {}; }
  const save = () => { try { localStorage.setItem(KEY, JSON.stringify(answers)); } catch (e) {} ; progress(); };
  const who = document.getElementById('who');
  try { who.value = localStorage.getItem(KEY + ':who') || ''; } catch (e) {}
  who.addEventListener('input', () => { try { localStorage.setItem(KEY + ':who', who.value); } catch (e) {} });
  const pick = document.getElementById('pick');
  CASES.forEach((c, i) => { const o = document.createElement('option'); o.value = i; o.textContent = c.case_id + ' (' + c.language + ')'; pick.appendChild(o); });
  let cur = 0;
  function progress() {
    const n = CASES.filter(c => answers[c.case_id] && answers[c.case_id].verdict).length;
    document.getElementById('progress').textContent = n + ' of ' + CASES.length + ' cases answered';
    Array.from(pick.options).forEach((o, i) => { const a = answers[CASES[i].case_id]; o.textContent = (a && a.verdict ? '\\u2713 ' : '') + CASES[i].case_id + ' (' + CASES[i].language + ')'; });
  }
  function esc(s) { return String(s).replace(/[&<>"]/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[ch])); }
  function selected(c) {
    const a = answers[c.case_id];
    if (a && a.lines) return a.lines;
    const out = {};
    c.ai_locations.forEach(l => { (out[l.file_path] = out[l.file_path] || []); for (let n = l.line_start; n <= l.line_end; n++) out[l.file_path].push(n); });
    return out;
  }
  function render() {
    const c = CASES[cur]; pick.value = cur;
    const sel = selected(c); const a = answers[c.case_id] || {};
    const ref = c.advisory ? '<a href="https://github.com/advisories/' + esc(c.advisory) + '">' + esc(c.advisory) + '</a>' : (c.bugfix_pr ? '<a href="' + esc(c.bugfix_pr) + '">bug-fix PR</a>' : '');
    let h = '<section class="card"><h2 style="font-size:17px;margin:0">' + esc(c.case_id) + ' <span class="muted">' + esc(c.language) + ', ' + esc(c.group) + ', ' + c.changed_lines + ' changed lines in ' + c.files + ' files</span></h2>' +
      '<p><b>What the fix was about (AI summary):</b> ' + esc(c.why) + '</p>' +
      '<p class="muted">' + esc(c.repo) + ' (' + esc(c.license) + ') &middot; <a href="' + esc(c.fix_url) + '">the upstream fix</a> ' + ref + ' &middot; <a href="' + esc(c.compare_url) + '">the upstream commit range</a></p></section>';
    h += '<div class="diff" role="group" aria-label="Diff; tick the head lines that hold the bug">';
    c.rows.forEach((r, i) => {
      if (r.t === 'file') { h += '<div class="row file">' + esc(r.path) + '</div>'; return; }
      if (r.t === 'hunk') { h += '<div class="row hunk">' + esc(r.text) + '</div>'; return; }
      if (r.t === 'del') { h += '<div class="row del"><span></span><span class="n">' + r.old + '</span><span class="n"></span><span>-' + esc(r.text) + '</span></div>'; return; }
      const on = (sel[r.path] || []).indexOf(r.new) >= 0;
      const id = 'l' + i;
      h += '<div class="row ' + (r.t === 'add' ? 'add' : '') + (on ? ' on' : '') + '"><label for="' + id + '"><input type="checkbox" id="' + id + '" data-path="' + esc(r.path) + '" data-line="' + r.new + '"' + (on ? ' checked' : '') + ' aria-label="head line ' + r.new + ' of ' + esc(r.path) + '"><span class="n">' + (r.old || '') + '</span><span class="n">' + r.new + '</span><span>' + (r.t === 'add' ? '+' : ' ') + esc(r.text) + '</span></label></div>';
    });
    h += '</div>';
    h += '<fieldset><legend>Your verdict</legend>' +
      ['confirmed:The ticked AI lines are right', 'edited:I corrected the ticked lines', 'unusable:This case is unusable (the bug is not in this diff, or it is unclear)'].map(v => { const [k, t] = v.split(':'); return '<label style="display:block"><input type="radio" name="verdict" value="' + k + '"' + (a.verdict === k ? ' checked' : '') + '> ' + t + '</label>'; }).join('') +
      '<label style="display:block;margin-top:8px">Notes (optional)<br><textarea id="notes" rows="2" style="width:100%">' + esc(a.notes || '') + '</textarea></label>' +
      (a.verdict ? '<p class="done">Answered.</p>' : '') + '</fieldset>';
    const sheet = document.getElementById('sheet'); sheet.innerHTML = h;
    sheet.querySelectorAll('input[type=checkbox]').forEach(cb => cb.addEventListener('change', () => {
      const lines = {}; sheet.querySelectorAll('input[type=checkbox]:checked').forEach(x => { (lines[x.dataset.path] = lines[x.dataset.path] || []).push(+x.dataset.line); });
      cb.closest('.row').classList.toggle('on', cb.checked);
      const prev = answers[c.case_id] || {}; answers[c.case_id] = Object.assign(prev, { lines: lines });
      if (prev.verdict === 'confirmed') { prev.verdict = 'edited'; const e = sheet.querySelector('input[name=verdict][value=edited]'); if (e) e.checked = true; }
      save(); }));
    sheet.querySelectorAll('input[name=verdict]').forEach(rb => rb.addEventListener('change', () => {
      const prev = answers[c.case_id] || {}; prev.verdict = rb.value; if (!prev.lines) prev.lines = selected(c); answers[c.case_id] = prev; save(); render(); }));
    document.getElementById('notes').addEventListener('input', e => { const prev = answers[c.case_id] || {}; prev.notes = e.target.value; answers[c.case_id] = prev; save(); });
    progress();
  }
  pick.addEventListener('change', () => { cur = +pick.value; render(); window.scrollTo(0, 0); });
  document.getElementById('prev').addEventListener('click', () => { cur = (cur + CASES.length - 1) % CASES.length; render(); window.scrollTo(0, 0); });
  document.getElementById('next').addEventListener('click', () => { cur = (cur + 1) % CASES.length; render(); window.scrollTo(0, 0); });
  document.getElementById('dl').addEventListener('click', () => {
    if (!who.value.trim()) { alert('Please type your name first.'); who.focus(); return; }
    const out = { kit: 'real_v3', labelled_by: who.value.trim(), exported_at: new Date().toISOString(), answers: [] };
    CASES.forEach(c => { const a = answers[c.case_id]; if (a && a.verdict) out.answers.push({ case_id: c.case_id, verdict: a.verdict, lines: a.lines || selected(c), notes: a.notes || '' }); });
    const blob = new Blob([JSON.stringify(out, null, 1)], { type: 'application/json' });
    const link = document.createElement('a'); link.href = URL.createObjectURL(blob);
    link.download = 'real_v3_labels_' + who.value.trim().replace(/[^A-Za-z0-9]+/g, '_') + '.json'; link.click();
  });
  render();
})();
</script>
</body>
</html>
"""


def cmd_make(n: int, out: Path | None = None) -> Path:
    cases = load_cases()
    subset = pick_subset(cases, n)
    data = [sheet_data(cases[cid]) for cid in subset]
    page = out or KIT / "index.html"
    page.parent.mkdir(parents=True, exist_ok=True)
    KIT.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(data, ensure_ascii=False).replace("</", "<\\/")
    write_atomic(page, PAGE.replace("__DATA__", blob))
    write_atomic(KIT / "subset.json", json.dumps({"seed": SEED, "cases": subset}, indent=1) + "\n")
    langs: dict[str, int] = defaultdict(int)
    for cid in subset:
        langs[cases[cid]["language"]] += 1
    print(f"kit: {len(subset)} cases {dict(sorted(langs.items()))} -> {page}")
    return page


def write_atomic(path: Path, text: str) -> None:
    """Write via a temp file in the same folder and rename, so a crash never
    leaves a half-written case or labels file."""
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(path)


# ---------------------------------------------------------------- import / apply


def ranges_of(case: dict, lines: dict[str, list[int]]) -> list[dict]:
    """Ticked head lines -> locations (contiguous runs, split at hunk borders),
    each checked to lie on the new side of one hunk."""
    diffs = {fd.new_path: fd for fd in parse_files(case["files"])}
    out = []
    for path, nums in sorted(lines.items()):
        if path not in diffs:
            raise ValueError(f"{case['case_id']}: {path} is not a file of this PR")
        run: list[int] = []
        for n in sorted(set(nums)):
            if run and n == run[-1] + 1 and diffs[path].is_new_side_range(run[0], n):
                run.append(n)
                continue
            if run:
                out.append({"file_path": path, "line_start": run[0], "line_end": run[-1]})
            if not diffs[path].is_new_side_range(n, n):
                raise ValueError(f"{case['case_id']}: line {n} of {path} is not in the diff")
            run = [n]
        if run:
            out.append({"file_path": path, "line_start": run[0], "line_end": run[-1]})
    return out


def apply_labels(cases_dir: Path, record: dict) -> list[str]:
    """Rewrite cases from human_labels.json; returns the case ids changed.
    An agreed entry sets the human label; a conflict puts the case back to the
    AI label (a person's earlier import no longer stands alone)."""
    changed = []
    for cid, entry in sorted(record.get("cases", {}).items()):
        path = cases_dir / f"{cid}.json"
        if not path.is_file():
            continue
        case = json.loads(path.read_text(encoding="utf-8"))
        if case["source"].get("from_real_v2") != entry["from_real_v2"]:
            raise SystemExit(f"{cid}: case ids moved after a rebuild; re-key human_labels.json")
        gt = case["ground_truth"][0]
        if entry.get("status") != "agreed":
            if case.get("label_source") != "human":
                continue
            gt["locations"] = gt.pop("ai_locations", gt["locations"])
            gt.update(gt["locations"][0])
            gt["label_source"] = "ai"
            case["label_source"] = "ai"
            case.pop("exclude", None)
            case.pop("human_label", None)
        else:
            gt.setdefault("ai_locations", gt["locations"])
            if entry["verdict"] == "unusable":
                case["exclude"] = True
            else:
                case.pop("exclude", None)
                gt["locations"] = entry["locations"]
                gt.update(entry["locations"][0])
            gt["label_source"] = "human"
            case["label_source"] = "human"
            case["human_label"] = {
                "verdict": entry["verdict"],
                "labelled_by": entry["labelled_by"],
                "labelled_at": entry["labelled_at"],
            }
        write_atomic(path, json.dumps(case, indent=1, ensure_ascii=False) + "\n")
        changed.append(cid)
    return changed


def _check_lines(where: str, lines: object) -> dict[str, list[int]]:
    """`lines` must be {file path: [head line numbers]}; anything else is refused."""
    if not isinstance(lines, dict):
        raise SystemExit(f"{where}: lines must be an object of file -> line numbers")
    for path, nums in lines.items():
        if not isinstance(path, str) or not isinstance(nums, list):
            raise SystemExit(f"{where}: lines[{path!r}] must be a list")
        if not all(isinstance(n, int) and not isinstance(n, bool) and n > 0 for n in nums):
            raise SystemExit(f"{where}: lines[{path!r}] must hold positive whole numbers")
    return lines  # type: ignore[return-value]


def merge_answers(cases: dict[str, dict], files: list[Path], record: dict) -> dict:
    subset = set(json.loads((KIT / "subset.json").read_text())["cases"])
    per_case: dict[str, list[dict]] = defaultdict(list)
    for cid, entry in record.get("cases", {}).items():
        per_case[cid].extend(entry.get("answers", []))
    for f in files:
        doc = json.loads(f.read_text(encoding="utf-8"))
        if doc.get("kit") != "real_v3":
            raise SystemExit(f"{f}: not a real_v3 answers file")
        who = str(doc.get("labelled_by") or "").strip()
        if not who:
            raise SystemExit(f"{f}: no labeller name")
        for a in doc["answers"]:
            cid = a["case_id"]
            if cid not in subset or cid not in cases:
                raise SystemExit(f"{f}: {cid} is not in the kit")
            if a["verdict"] not in VERDICTS:
                raise SystemExit(f"{f}: {cid}: unknown verdict {a['verdict']!r}")
            lines = _check_lines(f"{f}: {cid}", a.get("lines", {}))
            locs = [] if a["verdict"] == "unusable" else ranges_of(cases[cid], lines)
            if a["verdict"] != "unusable" and not locs:
                raise SystemExit(f"{f}: {cid}: no lines ticked")
            per_case[cid] = [x for x in per_case[cid] if x["labelled_by"] != who] + [
                {
                    "labelled_by": who,
                    "labelled_at": str(doc.get("exported_at") or "")[:10],
                    "verdict": a["verdict"],
                    "locations": locs,
                    "notes": str(a.get("notes") or "")[:500],
                }
            ]
    out: dict = {"cases": {}}
    for cid, answers in sorted(per_case.items()):
        verdicts = {x["verdict"] == "unusable" for x in answers}
        spans = {json.dumps(x["locations"], sort_keys=True) for x in answers}
        agreed = len(verdicts) == 1 and len(spans) == 1
        first = answers[0]
        out["cases"][cid] = {
            "from_real_v2": cases[cid]["source"]["from_real_v2"],
            "status": "agreed" if agreed else "conflict",
            "verdict": first["verdict"] if agreed else "conflict",
            "locations": first["locations"] if agreed else [],
            "labelled_by": ", ".join(sorted(x["labelled_by"] for x in answers)),
            "labelled_at": max(x["labelled_at"] for x in answers),
            "answers": answers,
        }
    out["updated_at"] = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    return out


def cmd_import(files: list[Path]) -> None:
    cases = load_cases()
    record = json.loads(LABELS.read_text(encoding="utf-8")) if LABELS.is_file() else {}
    record = merge_answers(cases, files, record)
    write_atomic(LABELS, json.dumps(record, indent=1) + "\n")
    changed = apply_labels(DATASET / "cases", record)
    conflicts = [cid for cid, e in record["cases"].items() if e["status"] == "conflict"]
    print(
        f"human labels applied to {len(changed)} cases; conflicts (left ai): {conflicts or 'none'}"
    )
    print("now run: python scripts/build_real_v3.py manifest")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["make", "import", "apply"])
    ap.add_argument("files", nargs="*", type=Path)
    ap.add_argument("--n", type=int, default=60)
    ap.add_argument("--out", type=Path, default=None, help="(make) where to write the page")
    args = ap.parse_args()
    if args.action == "make":
        cmd_make(args.n, args.out)
    elif args.action == "import":
        if not args.files:
            raise SystemExit("give the answers JSON file(s) the labellers sent")
        cmd_import(args.files)
    else:
        record = json.loads(LABELS.read_text(encoding="utf-8")) if LABELS.is_file() else {}
        print(f"re-applied to {len(apply_labels(DATASET / 'cases', record))} cases")


if __name__ == "__main__":
    main()

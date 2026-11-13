"""Build eval/datasets/real_v1 (real-world PRs) from eval/datasets/real_v1/sources.json.

    python scripts/build_real_v1.py [--cache /tmp/claude-realbench/cache]

Every case comes from a real public GitHub commit (network needed to rebuild;
the committed case JSON is the dataset, this script is its provenance):

  buggy  a fix commit referenced by a GitHub Security Advisory. The case is
         the PR that INTRODUCES the bug: base = the fixed file (the fix
         commit), head = the vulnerable file (its parent). The labelled bug
         lines are the head-side lines the fix changed; where the fix only
         ADDED code (a missing check), the label is the head line at the point
         where that code is missing (the line before and after it).
  clean  an ordinary merged commit (refactor, small feature, performance)
         with no known bug, applied forward: base = parent, head = commit.

Only an excerpt of each file is stored: the changed region widened to whole
top-level blocks plus 40 lines of context (at most 400 lines), so line numbers
are excerpt-relative. Test, docs and generated files are left out. PR titles
are neutral ("Update <file>") for buggy and clean cases alike, so the title
never gives the answer away.

A source entry may override the automatic labels with
  "labels": [{"file": "path", "lines": [[start, end], ...], "why": "..."}]
(head-side, excerpt-relative line numbers) after a human read of the diff.
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import subprocess
import sys
import urllib.request
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ido.review.diffmodel import parse_files  # noqa: E402

OUT = ROOT / "eval" / "datasets" / "real_v1"
CONTEXT = 40
MAX_SPAN = 400
TUNING_POSITIONS = {0, 2}
LANG = {".py": "python", ".ts": "typescript", ".js": "javascript", ".mjs": "javascript"}
LANG[".cjs"] = "javascript"
CATEGORY = {"security": "security", "logic": "correctness", "quality": "performance"}
COMMENT = re.compile(r"^\s*(#|//|/\*|\*|\"\"\"|'''|$)")


def fetch(repo: str, sha: str, path: str, cache: Path) -> str:
    target = cache / repo.replace("/", "__") / sha / path
    if target.is_file():
        return target.read_text(encoding="utf-8")
    url = f"https://raw.githubusercontent.com/{repo}/{sha}/{path}"
    with urllib.request.urlopen(url, timeout=60) as resp:  # noqa: S310 - fixed https host
        text = resp.read().decode("utf-8")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")
    return text


def parent_of(repo: str, sha: str, cache: Path) -> str:
    target = cache / repo.replace("/", "__") / sha / ".parent"
    if target.is_file():
        return target.read_text().strip()
    out = subprocess.run(
        ["gh", "api", f"repos/{repo}/commits/{sha}", "--jq", ".parents[0].sha"],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(out)
    return out


def license_of(repo: str, cache: Path) -> str:
    target = cache / repo.replace("/", "__") / ".license"
    if target.is_file():
        return target.read_text().strip()
    out = subprocess.run(
        ["gh", "api", f"repos/{repo}", "--jq", '.license.spdx_id // "unknown"'],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    ).stdout.strip()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(out)
    return out


def _top_level(line: str) -> bool:
    return bool(line.strip()) and not line[0].isspace() and not COMMENT.match(line)


def excerpt(
    a: list[str], b: list[str]
) -> tuple[list[str], list[str], list[tuple[int, int, int, int]]]:
    """Excerpts of a (base) and b (head) around their differences.

    Returns (a_excerpt, b_excerpt, opcodes in excerpt coordinates)."""
    ops = [
        o
        for o in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes()
        if o[0] != "equal"
    ]
    if not ops:
        raise ValueError("no change")
    a_lo, a_hi = ops[0][1], ops[-1][2]
    b_hi = ops[-1][4]
    start = max(0, a_lo - CONTEXT)
    # widen to the enclosing top-level block (whole functions/classes read better)
    probe = a_lo
    while probe > 0 and not _top_level(a[probe]) and a_lo - probe < 120:
        probe -= 1
    start = max(0, min(start, probe))
    end_a = min(len(a), a_hi + CONTEXT)
    probe = a_hi
    while probe < len(a) and not _top_level(a[probe]) and probe - a_hi < 120:
        probe += 1
    end_a = min(len(a), max(end_a, probe))
    if end_a - start > MAX_SPAN:
        end_a = min(len(a), max(a_hi + 10, start + MAX_SPAN))
    if end_a - start > MAX_SPAN + 60:
        raise ValueError(f"change spans {a_hi - a_lo} lines, too large for an excerpt")
    # lines before a_lo are identical in a and b; lines after a_hi/b_hi too
    end_b = b_hi + (end_a - a_hi)
    shifted = [(t, i1 - start, i2 - start, j1 - start, j2 - start) for t, i1, i2, j1, j2 in ops]
    return a[start:end_a], b[start:end_b], [(i1, i2, j1, j2) for _, i1, i2, j1, j2 in shifted]


def unified_patch(old: str, new: str) -> str:
    lines = list(
        difflib.unified_diff(old.splitlines(keepends=True), new.splitlines(keepends=True), n=3)
    )
    body = lines[2:] if len(lines) >= 2 else []
    return "".join(ln if ln.endswith("\n") else ln + "\n" for ln in body)


def auto_regions(a: list[str], b: list[str], ops: list) -> list[list[int]]:
    """Head-side (b) 1-based line ranges the fix changed; comment-only edits skipped."""
    regions: list[list[int]] = []
    for i1, i2, j1, j2 in ops:
        changed = a[i1:i2] + b[j1:j2]
        if all(COMMENT.match(x) for x in changed):
            continue
        if j2 > j1:
            lo, hi = j1 + 1, j2
        else:  # the fix added code; the head lacks it between lines j1 and j1+1
            lo, hi = max(1, j1), min(len(b), j1 + 1)
        if regions and lo - regions[-1][1] <= 3:
            regions[-1][1] = max(regions[-1][1], hi)
        else:
            regions.append([lo, hi])
    return regions


def build_entry(src: dict, cache: Path) -> dict:
    repo, sha = src["commit"].split("@")
    parent = parent_of(repo, sha, cache)
    buggy = src["kind"] != "clean"
    base_sha, head_sha = (sha, parent) if buggy else (parent, sha)
    base_files: dict[str, str] = {}
    head_files: dict[str, str] = {}
    locations: list[dict] = []
    for path in src["files"]:
        a_full = fetch(repo, base_sha, path, cache).splitlines(keepends=True)
        b_full = fetch(repo, head_sha, path, cache).splitlines(keepends=True)
        a, b, ops = excerpt(a_full, b_full)
        base_files[path] = "".join(a)
        head_files[path] = "".join(b)
        if buggy:
            for lo, hi in auto_regions(a, b, ops):
                locations.append({"file_path": path, "line_start": lo, "line_end": hi})
    files = []
    for path in src["files"]:
        patch = unified_patch(base_files[path], head_files[path])
        files.append(
            {
                "filename": path,
                "status": "modified",
                "additions": sum(1 for ln in patch.splitlines() if ln.startswith("+")),
                "deletions": sum(1 for ln in patch.splitlines() if ln.startswith("-")),
                "patch": patch,
            }
        )
    if buggy and src.get("labels"):
        locations = [
            {"file_path": lab["file"], "line_start": s, "line_end": e}
            for lab in src["labels"]
            for s, e in lab["lines"]
        ]
    parsed = {fd.new_path: fd for fd in parse_files(files)}
    for loc in locations:
        fd = parsed[loc["file_path"]]
        if not fd.is_new_side_range(loc["line_start"], loc["line_end"]):
            raise SystemExit(f"{src['commit']}: label {loc} is outside the diff")
    ground_truth = []
    if buggy:
        if not locations:
            raise SystemExit(f"{src['commit']}: no labelled lines")
        why = next((lab.get("why") for lab in src.get("labels") or [] if lab.get("why")), None)
        first = locations[0]
        ground_truth.append(
            {
                **first,
                "locations": locations,
                "category": CATEGORY[src["kind"]],
                "severity": "high" if src["kind"] == "security" else "medium",
                "bug_type": src.get("bug_type") or src["summary"][:80],
                "cwe": ",".join(src.get("cwes") or []) or None,
                "why": why or src["summary"],
            }
        )
    ext = Path(src["files"][0]).suffix
    return {
        "group": src["kind"] if buggy else "clean",
        "language": LANG.get(ext, ext.lstrip(".")),
        "repo": repo,
        "license": license_of(repo, cache),
        "commit_url": f"https://github.com/{repo}/commit/{sha}",
        "advisory": src.get("ghsa"),
        "cve": src.get("cve"),
        "pr_title": "Update " + ", ".join(Path(p).name for p in src["files"]),
        "pr_description": "",
        "base_files": base_files,
        "head_files": head_files,
        "files": files,
        "ground_truth": ground_truth,
    }


def write_sources(cases: list[dict]) -> None:
    rows = [
        "# real_v1 sources",
        "",
        "Every case, where it comes from and under which licence. Buggy cases are reversed",
        "fixes (head = the vulnerable parent of the fix commit); clean cases are forward commits",
        "with no known bug. Generated by `scripts/build_real_v1.py`; do not edit by hand.",
        "",
        "| case | split | group | language | repo (licence) | commit | advisory | what the fix was about |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for c in sorted(cases, key=lambda c: (c["group"] == "clean", c["case_id"])):
        s = c["source"]
        sha = s["commit_url"].rsplit("/", 1)[1][:10]
        adv = (
            f"[{s['advisory']}](https://github.com/advisories/{s['advisory']})"
            + (f" {s['cve']}" if s["cve"] else "")
            if s["advisory"]
            else "-"
        )
        what = (
            c["ground_truth"][0]["why"].replace("|", "\\|") if c["ground_truth"] else "no known bug"
        )
        rows.append(
            f"| {c['case_id']} | {c['split']} | {c['group']} | {c['language']} | "
            f"{s['repo']} ({s['license']}) | [{sha}]({s['commit_url']}) | {adv} | {what} |"
        )
    (OUT / "SOURCES.md").write_text("\n".join(rows) + "\n", encoding="utf-8")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default="/tmp/claude-realbench/cache")
    args = ap.parse_args()
    cache = Path(args.cache)
    sources = json.loads((OUT / "sources.json").read_text(encoding="utf-8"))
    built = []
    for src in sources:
        if src.get("drop"):
            continue
        try:
            entry = build_entry(src, cache)
        except ValueError as exc:
            print(f"skip {src['commit']}: {exc}", file=sys.stderr)
            continue
        built.append((src, entry))
    # neutral, deterministic ids: <project>_<nn>, numbered in commit-sha order
    built.sort(key=lambda t: t[0]["commit"])
    per_project: dict[str, int] = defaultdict(int)
    cases = []
    for _src, entry in built:
        project = re.sub(r"[^a-z0-9]+", "", entry["repo"].split("/")[1].lower())
        per_project[project] += 1
        cid = f"{project}_{per_project[project]:02d}"
        gt = entry["ground_truth"]
        cases.append(
            {
                "case_id": cid,
                "group": entry["group"],
                "split": "",
                "bug_type": gt[0]["bug_type"] if gt else "clean",
                "language": entry["language"],
                "provenance": (
                    f"real-world: {entry['commit_url']}"
                    + (
                        f" ({entry['advisory']}" + (f", {entry['cve']})" if entry["cve"] else ")")
                        if entry["advisory"]
                        else ""
                    )
                    + (
                        "; reversed fix (head = vulnerable parent)"
                        if gt
                        else "; forward commit, no known bug"
                    )
                    + f"; license {entry['license']}; excerpt"
                ),
                "source": {
                    "repo": entry["repo"],
                    "commit_url": entry["commit_url"],
                    "advisory": entry["advisory"],
                    "cve": entry["cve"],
                    "license": entry["license"],
                    "kind": "reversed-fix" if gt else "clean-commit",
                },
                "pr_title": entry["pr_title"],
                "pr_description": entry["pr_description"],
                "base_files": entry["base_files"],
                "head_files": entry["head_files"],
                "files": entry["files"],
                "ground_truth": gt,
            }
        )
    group_pos: dict[str, int] = defaultdict(int)
    for c in sorted(cases, key=lambda c: c["case_id"]):
        pos = group_pos[c["group"]] % 5
        group_pos[c["group"]] += 1
        c["split"] = "tuning" if pos in TUNING_POSITIONS else "heldout"
    cases_dir = OUT / "cases"
    cases_dir.mkdir(parents=True, exist_ok=True)
    for old in cases_dir.glob("*.json"):
        old.unlink()
    for c in cases:
        (cases_dir / f"{c['case_id']}.json").write_text(
            json.dumps(c, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    manifest = {
        "dataset": "real_v1",
        "cases": len(cases),
        "bugs": sum(len(c["ground_truth"]) for c in cases),
        "splits": {
            s: sorted(c["case_id"] for c in cases if c["split"] == s) for s in ("tuning", "heldout")
        },
        "groups": {
            g: sum(1 for c in cases if c["group"] == g) for g in sorted({c["group"] for c in cases})
        },
        "languages": {
            lang: sum(1 for c in cases if c["language"] == lang)
            for lang in sorted({c["language"] for c in cases})
        },
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    write_sources(cases)
    print(json.dumps({k: v for k, v in manifest.items() if k != "splits"}))


if __name__ == "__main__":
    main()

"""Build eval/datasets/bench_v1 from scripts/bench_v1_cases.py.

    uv run python scripts/build_bench_v1.py

For each hand-built case:
  1. unified patches (GitHub PR-files shape: hunks only, 3 context lines)
     are computed from the full base/head trees with difflib;
  2. every bug's `anchor` is resolved to the ONE head-side line containing it
     (zero or several matches is a build error) and checked to sit inside a
     changed hunk's new side, the same invariant G0 enforces on findings;
  3. the case is assigned to the `tuning` or `heldout` split (deterministic,
     stratified per group: positions 0 and 2 of every 5 go to tuning, about 40%).

Output is deterministic, so re-running produces no diff unless a case changed.
"""

from __future__ import annotations

import difflib
import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))

from bench_v1_cases import CASES  # noqa: E402

from ido.review.diffmodel import parse_files  # noqa: E402

OUT = ROOT / "eval" / "datasets" / "bench_v1"
TUNING_POSITIONS = {0, 2}


def unified_patch(old: str, new: str) -> str:
    lines = list(
        difflib.unified_diff(
            old.splitlines(keepends=True), new.splitlines(keepends=True), n=3, lineterm="\n"
        )
    )
    # drop the ---/+++ header: GitHub's `patch` field starts at the first @@
    body = [ln for ln in lines[2:]] if len(lines) >= 2 else []
    return "".join(ln if ln.endswith("\n") else ln + "\n" for ln in body)


def pr_files(base: dict[str, str], head: dict[str, str]) -> list[dict]:
    files: list[dict] = []
    for path in sorted(set(base) | set(head)):
        old, new = base.get(path, ""), head.get(path, "")
        if old == new:
            continue
        status = "added" if path not in base else ("removed" if path not in head else "modified")
        patch = unified_patch(old, new)
        additions = sum(
            1 for ln in patch.splitlines() if ln.startswith("+") and not ln.startswith("+++")
        )
        deletions = sum(
            1 for ln in patch.splitlines() if ln.startswith("-") and not ln.startswith("---")
        )
        files.append(
            {
                "filename": path,
                "status": status,
                "additions": additions,
                "deletions": deletions,
                "patch": patch,
            }
        )
    return files


def resolve_anchor(case_id: str, head: dict[str, str], b: dict) -> int:
    lines = head[b["file"]].splitlines()
    hits = [i + 1 for i, text in enumerate(lines) if b["anchor"] in text]
    if len(hits) != 1:
        raise SystemExit(f"{case_id}: anchor {b['anchor']!r} matched {len(hits)} lines")
    return hits[0]


def build() -> list[dict]:
    out: list[dict] = []
    seen: set[str] = set()
    group_pos: dict[str, int] = defaultdict(int)
    for raw in CASES:
        cid = raw["case_id"]
        if cid in seen:
            raise SystemExit(f"duplicate case id {cid}")
        seen.add(cid)
        files = pr_files(raw["base_files"], raw["head_files"])
        parsed = {fd.new_path: fd for fd in parse_files(files)}
        ground_truth = []
        for b in raw["bugs"]:
            line = resolve_anchor(cid, raw["head_files"], b)
            fd = parsed.get(b["file"])
            if fd is None or not fd.is_new_side_range(line, line):
                raise SystemExit(f"{cid}: bug line {b['file']}:{line} is outside the diff")
            ground_truth.append(
                {
                    "file_path": b["file"],
                    "line_start": line,
                    "line_end": line,
                    "category": b["category"],
                    "severity": b["severity"],
                    "bug_type": b["bug_type"],
                    "cwe": b["cwe"],
                    "why": b["why"],
                }
            )
        pos = group_pos[raw["group"]] % 5
        group_pos[raw["group"]] += 1
        split = "tuning" if pos in TUNING_POSITIONS else "heldout"
        bug_type = raw["bugs"][0]["bug_type"] if len(raw["bugs"]) == 1 else "multiple"
        out.append(
            {
                "case_id": cid,
                "group": raw["group"],
                "split": split,
                "bug_type": "clean" if not raw["bugs"] else bug_type,
                "language": raw["language"],
                "provenance": "hand-built for Ido bench_v1; original code, planted bug(s)",
                "pr_title": raw["pr_title"],
                "pr_description": raw["pr_description"],
                "base_files": raw["base_files"],
                "head_files": raw["head_files"],
                "files": files,
                "ground_truth": ground_truth,
            }
        )
    return out


def main() -> None:
    cases = build()
    cases_dir = OUT / "cases"
    cases_dir.mkdir(parents=True, exist_ok=True)
    for old in cases_dir.glob("*.json"):
        old.unlink()
    for c in cases:
        (cases_dir / f"{c['case_id']}.json").write_text(
            json.dumps(c, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    manifest = {
        "dataset": "bench_v1",
        "cases": len(cases),
        "bugs": sum(len(c["ground_truth"]) for c in cases),
        "splits": {
            s: sorted(c["case_id"] for c in cases if c["split"] == s) for s in ("tuning", "heldout")
        },
        "groups": {
            g: sum(1 for c in cases if c["group"] == g) for g in sorted({c["group"] for c in cases})
        },
    }
    (OUT / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(
        f"wrote {manifest['cases']} cases, {manifest['bugs']} bugs; "
        f"tuning={len(manifest['splits']['tuning'])} heldout={len(manifest['splits']['heldout'])}; "
        f"groups={manifest['groups']}"
    )


if __name__ == "__main__":
    main()

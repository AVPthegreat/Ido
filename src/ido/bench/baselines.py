"""Trivial location baselines: what a score must beat on a dataset (no model calls).

  first-file     comment on the first file of the PR
  smallest-file  comment on the file with the fewest changed lines (ties: first)

Line level: one comment at the first changed head line of every hunk of the
chosen file (at most `review_max_inline_comments`, 8), scored by the normal
matcher (within +-2 lines of a bug location). File level: the share of buggy
PRs whose chosen file holds the bug, and the share of clean PRs flagged (always
100%: a baseline always comments). A reported reviewer score on real_v3 has to
beat both, or the dataset's file layout, not the reviewer, explains it.
"""

from __future__ import annotations

from typing import Any

from ido.review.diffmodel import parse_files

BASELINES = ("first-file", "smallest-file")
MAX_COMMENTS = 8


def chosen_file(files: list[dict], how: str) -> str | None:
    if not files:
        return None
    if how == "first-file":
        return str(files[0]["filename"])
    if how == "smallest-file":
        sizes = [(f.get("additions", 0) + f.get("deletions", 0), i) for i, f in enumerate(files)]
        return str(files[min(sizes)[1]]["filename"])
    raise ValueError(f"unknown baseline {how!r}; choose from {BASELINES}")


def posted_for(files: list[dict], how: str) -> list[dict]:
    """The baseline's comments: first changed head line of each hunk of the chosen file."""
    path = chosen_file(files, how)
    out: list[dict] = []
    for fd in parse_files(files):
        if fd.new_path != path:
            continue
        for hunk in fd.hunks:
            line = hunk.changed_new_lines[0] if hunk.changed_new_lines else hunk.new_start
            out.append(
                {
                    "file_path": path,
                    "line_start": line,
                    "line_end": line,
                    "category": "baseline",
                    "agent": f"baseline:{how}",
                    "evidence": [],
                }
            )
    return out[:MAX_COMMENTS]


def file_level(cases: list[Any], how: str) -> dict:
    """Share of buggy cases whose chosen file holds a bug location."""
    buggy = [c for c in cases if c.ground_truth]
    hits = 0
    for c in buggy:
        path = chosen_file(c.files, how)
        bug_files = {
            loc["file_path"] for gt in c.ground_truth for loc in gt.get("locations") or [gt]
        }
        hits += path in bug_files
    expected = sum(1 / len(c.files) for c in buggy if c.files)
    return {
        "buggy_cases": len(buggy),
        "bug_file_chosen": hits,
        "share": round(hits / len(buggy), 4) if buggy else None,
        "uniform_expectation": round(expected / len(buggy), 4) if buggy else None,
    }

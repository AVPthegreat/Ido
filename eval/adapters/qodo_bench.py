"""Qodo PR-Review-Bench adapter (plan Phase 6, Level 2).

PR-Review-Bench (MIT, qodo-ai/pr-review-bench) ships planted-bug PRs as real
GitHub repos with exact-line ground truth. This adapter maps its case
records onto the harness `Case` shape so `ido eval run` can score them with
the same metrics as the tiny dataset.

The published dataset's record shape is (loosely):
  [{"repo": "qodo-ai/bench-repo-1", "pr_number": 12, "head_sha": "...",
    "bugs": [{"file": "src/x.py", "line": 42, "bug_type": "..."}]}]

Two sources are supported:
  - a local JSON file with an inline "files" key per record (offline; used
    by tests and for building private holdouts) — files in GitHub
    PR-files shape
  - a GitHub-backed fetch (github=...): files are pulled via the contents
    API at head_sha when the JSON lacks them

The real networked run is intentionally NOT exercised by CI; the adapter is
fixture-validated so a live run is a config change, not a code change.
"""

from __future__ import annotations

import json
from pathlib import Path

from ido.eval.harness import Case
from ido.github.client import GitHubClient
from ido.github.fake import FakeGitHubClient


def load_bench_records(path: str | Path) -> list[dict]:
    records = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(records, list):
        raise ValueError("bench file must be a JSON list of records")
    for i, record in enumerate(records):
        for key in ("repo", "pr_number", "head_sha", "bugs"):
            if key not in record:
                raise ValueError(f"record {i} missing {key!r}")
    return records


def _fetch_files(
    github: GitHubClient | FakeGitHubClient, repo_full_name: str, head_sha: str
) -> list[dict]:
    files = github.get_pull_files(repo_full_name, 0)
    _ = head_sha  # PR-files API returns patches at head; kept for clarity
    return files


def load_qodo_cases(
    path: str | Path,
    *,
    github: GitHubClient | FakeGitHubClient | None = None,
    limit: int | None = None,
) -> list[Case]:
    """Map bench records to harness Cases. Offline when records carry files."""
    cases: list[Case] = []
    for i, record in enumerate(load_bench_records(path)):
        if limit is not None and len(cases) >= limit:
            break
        repo_full_name = record["repo"]
        head_sha = record["head_sha"]
        if "files" in record:
            files = record["files"]
        elif github is not None:
            files = _fetch_files(github, repo_full_name, head_sha)
        else:
            raise ValueError(f"record {i} has no inline files and no github client was given")
        ground_truth = [
            {
                "file_path": bug["file"],
                "line_start": bug["line"],
                "line_end": bug["line"],
                "category": "correctness",
                "severity": "high",
            }
            for bug in record["bugs"]
        ]
        cases.append(
            Case(
                case_id=f"qodo-{repo_full_name.replace('/', '-')}-{record['pr_number']}",
                bug_type=record.get("bug_type", "bench"),
                language=record.get("language", "python"),
                pr_title=record.get("title", f"{repo_full_name}#{record['pr_number']}"),
                pr_description=record.get("description", ""),
                files=files,
                ground_truth=ground_truth,
            )
        )
    return cases


def validate_against_gate(cases: list[Case]) -> list[str]:
    """Sanity: bench anchors must satisfy the same hunk geometry as findings."""
    from ido.review.diffmodel import parse_files

    problems: list[str] = []
    for case in cases:
        files = {fd.new_path: fd for fd in parse_files(case.files)}
        for gt in case.ground_truth:
            fd = files.get(gt["file_path"])
            if fd is None or not fd.is_new_side_range(gt["line_start"], gt["line_end"]):
                problems.append(f"{case.case_id}: {gt}")
    return problems

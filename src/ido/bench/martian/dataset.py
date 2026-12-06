"""Martian benchmark data: the pinned checkout, the golden PR list, the PR cases.

Nothing here downloads a repository's history. The benchmark repo is fetched
at one pinned commit (depth 1, sparse: `offline/` only). Each benchmark PR is
fetched as:

  1. GitHub API: PR metadata (head/base SHA, title, body) and the changed files
     with their patches (the same data Ido reads from GitHub in production);
  2. a throw-away partial clone (`--depth 1 --filter=blob:none`) of just the
     head and base commits, from which only the changed files' blobs are read
     (Ido uses full file contents for context);
  3. the clone is deleted at once; a small case JSON stays in `cases/`.

The case JSON is the `ido.bench.runner.BenchCase` layout plus the Martian keys
(`martian_url`, `source_repo`, `golden_comments`), so the existing runner can
review it unchanged.
"""

from __future__ import annotations

import contextlib
import json
import re
import shutil
import subprocess
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

BENCH_REPO_URL = "https://github.com/withmartian/code-review-benchmark.git"
# Pinned so a score is reproducible: the commit of 2026-11-20 (latest on 2026-12-06).
BENCH_COMMIT = "23a35d0d64f7de5a68e5679da08414e0edacea9b"
BENCH_SOURCES = ("sentry", "grafana", "keycloak", "discourse", "cal_dot_com")
LANGUAGE = {
    "sentry": "python",
    "grafana": "go",
    "keycloak": "java",
    "discourse": "ruby",
    "cal_dot_com": "typescript",
}
DEFAULT_DATA_DIR = Path(".martian-bench")
MAX_FILE_BYTES = 400_000  # larger changed files keep their patch but no full content
MAX_CASE_BYTES = 6_000_000  # per commit side; Ido's context budget uses far less
_PR_URL = re.compile(r"^https://github\.com/([\w.-]+)/([\w.-]+)/pull/(\d+)$")

# (argv, cwd) -> stdout; raises subprocess.CalledProcessError on failure
CommandRunner = Callable[[list[str], Path | None], str]


def run_command(argv: list[str], cwd: Path | None = None, timeout: float = 300) -> str:
    out = subprocess.run(  # noqa: S603 - argv built by this module, no shell
        argv, cwd=cwd, check=True, capture_output=True, text=True, timeout=timeout
    )
    return out.stdout


@dataclass(frozen=True)
class GoldenComment:
    comment: str
    severity: str
    category: str


@dataclass
class MartianPR:
    url: str
    title: str
    source_repo: str
    comments: list[GoldenComment] = field(default_factory=list)

    @property
    def owner_repo_number(self) -> tuple[str, str, int]:
        m = _PR_URL.match(self.url)
        if not m:
            raise ValueError(f"not a GitHub PR url: {self.url}")
        return m.group(1), m.group(2), int(m.group(3))

    @property
    def case_id(self) -> str:
        owner, repo, number = self.owner_repo_number
        return f"{self.source_repo}__{owner}__{repo}__{number}"


def benchmark_dir(data_dir: Path) -> Path:
    return data_dir / "benchmark"


def offline_dir(data_dir: Path) -> Path:
    return benchmark_dir(data_dir) / "offline"


def cases_dir(data_dir: Path) -> Path:
    return data_dir / "cases"


def fetch_benchmark(data_dir: Path, *, run: CommandRunner = run_command) -> Path:
    """Shallow, sparse checkout of the pinned benchmark commit (`offline/` only).
    Idempotent: an existing checkout at the pinned commit is kept."""
    target = benchmark_dir(data_dir)
    marker = target / ".ido-commit"
    if marker.is_file() and marker.read_text().strip() == BENCH_COMMIT:
        return offline_dir(data_dir)
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    run(["git", "init", "-q"], target)
    run(["git", "remote", "add", "origin", BENCH_REPO_URL], target)
    run(["git", "sparse-checkout", "set", "--no-cone", "/offline/"], target)
    run(["git", "fetch", "-q", "--depth", "1", "origin", BENCH_COMMIT], target)
    run(["git", "checkout", "-q", "FETCH_HEAD"], target)
    head = run(["git", "rev-parse", "HEAD"], target).strip()
    if head != BENCH_COMMIT:
        raise RuntimeError(f"benchmark checkout is at {head}, expected {BENCH_COMMIT}")
    shutil.rmtree(target / ".git")  # history is not needed; saves space
    marker.write_text(BENCH_COMMIT + "\n")
    return offline_dir(data_dir)


def load_prs(offline: Path) -> list[MartianPR]:
    """The benchmark PRs with their golden comments, in a stable order."""
    prs: list[MartianPR] = []
    for source in BENCH_SOURCES:
        path = offline / "golden_comments" / f"{source}.json"
        for entry in json.loads(path.read_text(encoding="utf-8")):
            prs.append(
                MartianPR(
                    url=entry["url"],
                    title=entry.get("pr_title", ""),
                    source_repo=source,
                    comments=[
                        GoldenComment(
                            comment=c["comment"],
                            severity=c.get("severity", ""),
                            category=c.get("category", ""),
                        )
                        for c in entry.get("comments", [])
                    ],
                )
            )
    if not prs:
        raise FileNotFoundError(f"no golden comments under {offline / 'golden_comments'}")
    return prs


def select_prs(
    prs: list[MartianPR], *, limit: int | None = None, only: list[str] | None = None
) -> list[MartianPR]:
    """`only`: PR urls or case ids. `limit`: first N, spread round-robin over the
    five source repos so a small run still covers several languages."""
    if only:
        wanted = set(only)
        chosen = [p for p in prs if p.url in wanted or p.case_id in wanted]
        missing = wanted - {p.url for p in chosen} - {p.case_id for p in chosen}
        if missing:
            raise ValueError(f"unknown benchmark PRs: {sorted(missing)}")
        prs = chosen
    if limit is None or limit >= len(prs):
        return prs
    by_source: dict[str, list[MartianPR]] = {}
    for p in prs:
        by_source.setdefault(p.source_repo, []).append(p)
    out: list[MartianPR] = []
    while len(out) < limit:
        for source in list(by_source):
            if by_source[source] and len(out) < limit:
                out.append(by_source[source].pop(0))
    return out


# --- per-PR fetch -----------------------------------------------------------------


def gh_api(path: str, *, run: CommandRunner = run_command) -> Any:
    """GET a GitHub REST path through the `gh` CLI (its own auth; nothing printed)."""
    return json.loads(run(["gh", "api", "-H", "Accept: application/vnd.github+json", path], None))


def pull_files(owner: str, repo: str, number: int, *, run: CommandRunner) -> list[dict]:
    files: list[dict] = []
    for page in range(1, 31):  # GitHub caps the list at 3000 files
        batch = gh_api(
            f"repos/{owner}/{repo}/pulls/{number}/files?per_page=100&page={page}", run=run
        )
        files.extend(batch)
        if len(batch) < 100:
            break
    return files


def _file_entry(f: dict) -> dict:
    entry = {
        "filename": f["filename"],
        "status": f.get("status", "modified"),
        "additions": f.get("additions", 0),
        "deletions": f.get("deletions", 0),
        "patch": f.get("patch", ""),
    }
    if f.get("previous_filename"):
        entry["previous_filename"] = f["previous_filename"]
    return entry


def _read_blobs(clone: Path, sha: str, paths: list[str], *, run: CommandRunner) -> dict[str, str]:
    """Full text of the regular files among `paths` at `sha`.

    `git ls-tree` (trees are local after the blob:none fetch) gives each
    entry's type and object id; only blobs are kept, so a submodule (gitlink)
    or directory is never read (reading a gitlink with `git show` would lazily
    fetch and print a whole commit). The needed blobs then come down in ONE
    fetch instead of one lazy round trip each. Oversized files, binaries and
    anything past MAX_CASE_BYTES keep their patch only.
    """
    if not paths:
        return {}
    listing = run(["git", "ls-tree", "-z", sha, "--", *paths], clone)
    blobs: list[tuple[str, str]] = []  # (oid, path)
    for entry in listing.split("\0"):
        if "\t" not in entry:
            continue
        meta, path = entry.split("\t", 1)
        parts = meta.split()
        if len(parts) == 3 and parts[1] == "blob":
            blobs.append((parts[2], path))
    for i in range(0, len(blobs), 200):
        oids = [oid for oid, _ in blobs[i : i + 200]]
        # on failure, cat-file below falls back to git's lazy fetch per blob
        with contextlib.suppress(subprocess.CalledProcessError):
            run(
                ["git", "-c", "fetch.negotiationAlgorithm=noop", "fetch", "-q", "--no-tags",
                 "--no-write-fetch-head", "--recurse-submodules=no", "--filter=blob:none",
                 "origin", *oids],
                clone,
            )  # fmt: skip
    out: dict[str, str] = {}
    total = 0
    for oid, path in blobs:
        try:
            size = int(run(["git", "cat-file", "-s", oid], clone).strip())
            if size > MAX_FILE_BYTES or total + size > MAX_CASE_BYTES:
                continue
            text = run(["git", "cat-file", "blob", oid], clone)
        except (subprocess.CalledProcessError, UnicodeDecodeError, ValueError):
            continue  # binary or not fetchable
        out[path] = text
        total += size
    return out


def fetch_case(
    pr: MartianPR, data_dir: Path, *, run: CommandRunner = run_command, force: bool = False
) -> Path:
    """Fetch one PR into `cases/<case_id>.json` (skipped if present, unless force)."""
    target = cases_dir(data_dir) / f"{pr.case_id}.json"
    if target.is_file() and not force:
        return target
    owner, repo, number = pr.owner_repo_number
    meta = gh_api(f"repos/{owner}/{repo}/pulls/{number}", run=run)
    head_sha, base_sha = meta["head"]["sha"], meta["base"]["sha"]
    files = [_file_entry(f) for f in pull_files(owner, repo, number, run=run)]
    head_paths = [f["filename"] for f in files if f["status"] != "removed"]
    base_paths = [
        f.get("previous_filename", f["filename"]) for f in files if f["status"] != "added"
    ]
    head_files: dict[str, str] = {}
    base_files: dict[str, str] = {}
    tmp_root = data_dir / "tmp"
    tmp_root.mkdir(parents=True, exist_ok=True)
    clone = Path(tempfile.mkdtemp(prefix="clone-", dir=tmp_root))
    try:
        run(["git", "init", "-q"], clone)
        run(["git", "remote", "add", "origin", f"https://github.com/{owner}/{repo}.git"], clone)
        try:
            run(
                [
                    "git",
                    "fetch",
                    "-q",
                    "--depth",
                    "1",
                    "--filter=blob:none",
                    "origin",
                    head_sha,
                    base_sha,
                ],
                clone,
            )
            have_base = True
        except subprocess.CalledProcessError:
            # base may be unreachable (force-pushed branch): head alone still works
            run(
                ["git", "fetch", "-q", "--depth", "1", "--filter=blob:none", "origin", head_sha],
                clone,
            )
            have_base = False
        head_files = _read_blobs(clone, head_sha, head_paths, run=run)
        if have_base:
            base_files = _read_blobs(clone, base_sha, base_paths, run=run)
    finally:
        shutil.rmtree(clone, ignore_errors=True)
    case = {
        "case_id": pr.case_id,
        "group": "martian",
        "split": "heldout",
        "language": LANGUAGE.get(pr.source_repo, "unknown"),
        "pr_title": meta.get("title") or pr.title,
        "pr_description": meta.get("body") or "",
        "files": files,
        "ground_truth": [],  # Martian scores with its LLM judge, not by line
        "base_files": base_files,
        "head_files": head_files,
        "martian_url": pr.url,
        "source_repo": pr.source_repo,
        "head_sha": head_sha,
        "base_sha": base_sha,
        "golden_comments": [c.__dict__ for c in pr.comments],
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(case, indent=1), encoding="utf-8")
    return target


def dir_size(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def clean(data_dir: Path) -> int:
    """Delete everything fetched or generated under data_dir. Returns bytes freed."""
    size = dir_size(data_dir)
    if data_dir.exists():
        shutil.rmtree(data_dir)
    return size

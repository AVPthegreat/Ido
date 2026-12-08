"""Map stack frames to repository files at the deployed sha; find the suspect commit.

A production path looks like `/srv/app/shop/pricing.py` or
`webpack:///./src/cart.js`; the repository path is some suffix of it
(`shop/pricing.py`). We try the suffixes from longest to shortest (at most six
contents-API reads per frame) and keep the first that exists at the
deployed sha. Library frames (site-packages, node_modules) are never mapped.

Suspect commit: the commit that last changed the crash line (GraphQL blame at
the deployed sha), else the latest commit touching the crash file, plus the
merged PR that shipped it. This is evidence for the human reading the PR,
not an input to the auto-merge decision.
"""

from __future__ import annotations

import logging
import re
from dataclasses import asdict, dataclass

from ido.prodfix.events import Frame

logger = logging.getLogger("ido.prodfix.locate")

MAX_FRAMES_MAPPED = 6
MAX_TRIES_PER_FRAME = 6
_SCHEME = re.compile(r"^[a-z]+:/+")


@dataclass
class MappedFrame:
    path: str  # repository-relative
    line: int
    function: str
    content: str  # the whole file at the deployed sha

    def to_dict(self, *, with_content: bool = False) -> dict:
        d = asdict(self)
        if not with_content:
            d.pop("content")
        return d


def candidate_paths(file: str) -> list[str]:
    """Repo-relative candidates for a production path, longest first."""
    p = _SCHEME.sub("", file.replace("\\", "/"))
    parts = [s for s in p.split("/") if s and s != "."]
    if not parts or any(s == ".." for s in parts):
        return []
    return ["/".join(parts[i:]) for i in range(len(parts))]


def map_frames(
    github: object,
    repo: str,
    sha: str,
    frames: list[Frame],
    unmapped: list[str] | None = None,
) -> list[MappedFrame]:
    """The app frames that exist in the repo at `sha`, crash site first.

    `unmapped` (when given) collects every examined app frame that is NOT a
    file:line at `sha` ("file:line"): a forged or stale frame."""
    mapped: list[MappedFrame] = []
    cache: dict[str, str | None] = {}
    for frame in [f for f in frames if f.in_app][: MAX_FRAMES_MAPPED * 2]:
        if len(mapped) >= MAX_FRAMES_MAPPED:
            break
        candidates = candidate_paths(frame.file)
        found = False
        # longest first: a short suffix like "utils.py" could name another
        # file; deploy roots ("/usr/src/app/") are only a few levels deep
        for path in candidates[:MAX_TRIES_PER_FRAME]:
            if path not in cache:
                try:
                    cache[path] = github.get_file_contents(repo, path, ref=sha)  # type: ignore[attr-defined]
                except Exception:  # noqa: BLE001 - 404 or unreadable: try the next suffix
                    cache[path] = None
            content = cache[path]
            if content is not None:
                if frame.line <= content.count("\n") + 1:
                    mapped.append(MappedFrame(path, frame.line, frame.function, content))
                    found = True
                break
        if not found and unmapped is not None:
            unmapped.append(f"{frame.file}:{frame.line}")
    return mapped


@dataclass
class Suspect:
    commit: str = ""
    how: str = ""  # blame | path_history | ""
    pr_number: int | None = None
    pr_title: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def find_suspect(github: object, repo: str, sha: str, frame: MappedFrame) -> Suspect:
    gh = github
    suspect = Suspect()
    try:
        suspect.commit = gh.blame_line(repo, sha, frame.path, frame.line)  # type: ignore[attr-defined]
        suspect.how = "blame" if suspect.commit else ""
    except Exception:  # noqa: BLE001 - blame is best effort
        logger.info("blame unavailable for %s", frame.path)
    if not suspect.commit:
        try:
            commits = gh.list_commits(repo, sha=sha, path=frame.path, per_page=1)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            commits = []
        if commits:
            suspect.commit = str(commits[0].get("sha") or "")
            suspect.how = "path_history" if suspect.commit else ""
    if suspect.commit:
        try:
            pulls = gh.commit_pulls(repo, suspect.commit)  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pulls = []
        merged = [p for p in pulls if p.get("merged_at")] or pulls
        if merged:
            suspect.pr_number = int(merged[0].get("number") or 0) or None
            suspect.pr_title = str(merged[0].get("title") or "")[:200]
    return suspect

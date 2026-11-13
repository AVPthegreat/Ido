"""Materialise the PR head's changed files into a throwaway directory.

Static tools need real files. We write only the files the PR touched, fetched
at the head commit, into a fresh temp dir. PR file names are untrusted input,
so every path is checked: no absolute paths, no '..' segments, and the
resolved target must stay inside the workspace (a crafted name must never
write outside it). The tools only parse these files; nothing is executed.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from ido.review.diffmodel import FileDiff

log = logging.getLogger(__name__)


@dataclass
class Workspace:
    root: Path
    written: list[str] = field(default_factory=list)  # repo-relative posix paths
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (path, reason)


def safe_relative(path: str) -> PurePosixPath | None:
    """Return a safe repo-relative path, or None if the name is hostile/odd."""
    if not path or "\x00" in path or "\\" in path:
        return None
    p = PurePosixPath(path)
    if p.is_absolute() or any(part in ("..", "") for part in p.parts):
        return None
    if p.parts and p.parts[0] == ".git":
        return None
    return p


def materialize(
    files: list[FileDiff],
    fetch: Callable[[str], str],
    root: Path,
    *,
    max_files: int = 60,
    max_bytes: int = 512_000,
) -> Workspace:
    """Write each non-removed changed file's head content under `root`.

    `fetch(path)` returns the file text at the PR head. A failing fetch skips
    that one file (recorded), never the whole stage.
    """
    ws = Workspace(root=root)
    root_resolved = root.resolve()
    for fdiff in files:
        path = fdiff.new_path
        if fdiff.status == "removed":
            continue
        if len(ws.written) >= max_files:
            ws.skipped.append((path, "static file cap"))
            continue
        rel = safe_relative(path)
        if rel is None:
            ws.skipped.append((path, "unsafe path"))
            continue
        target = (root / rel).resolve()
        if not target.is_relative_to(root_resolved):
            ws.skipped.append((path, "unsafe path"))
            continue
        try:
            text = fetch(path)
        except Exception as exc:  # noqa: BLE001 - one bad file never stops the stage
            ws.skipped.append((path, f"fetch failed: {type(exc).__name__}"))
            continue
        data = text.encode("utf-8", errors="replace")
        if len(data) > max_bytes:
            ws.skipped.append((path, "too large"))
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        except OSError as exc:
            ws.skipped.append((path, f"write failed: {type(exc).__name__}"))
            continue
        ws.written.append(rel.as_posix())
    if ws.skipped:
        log.info("static workspace skipped %d file(s)", len(ws.skipped))
    return ws

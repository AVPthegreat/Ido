"""Validation for repository paths chosen by a model (fix targets, test files).

A model-chosen path is untrusted input. Before Ido reads, writes or patches
it, the path must be a plain repository-relative path:

  - relative (no leading '/'), no backslashes, no NUL, no '..' or '.' parts,
    no empty parts ('a//b'), not under .git
  - only ordinary file-name characters
and, when it is joined to a directory on disk (safe_join), it must resolve
INSIDE that directory with no symlink anywhere on the way.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

# fullmatch: `$` alone would also accept a trailing newline ("a.py\n")
_PLAIN = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_./@+-]{0,250}")


def repo_path_problem(path: str) -> str | None:
    """Why `path` is not a plain repository-relative path, or None."""
    if not path or not _PLAIN.fullmatch(path):
        return f"{path[:80]!r} is not a plain relative path"
    parts = path.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return f"{path!r} has an empty, '.' or '..' part"
    if parts[0] == ".git":
        return f"{path!r} is inside .git"
    return None


def safe_join(root: Path, rel: str) -> Path:
    """root/rel, refusing anything that could leave root. Raises ValueError.

    Every existing component on the way is lstat'ed: a symlink (even one
    pointing back inside root) is refused, so a planted link cannot redirect
    a write. The final resolved path must be inside root."""
    problem = repo_path_problem(rel)
    if problem:
        raise ValueError(problem)
    base = root.resolve()
    current = base
    for part in rel.split("/"):
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            break  # the rest does not exist yet: nothing to follow
        if stat.S_ISLNK(st.st_mode):
            raise ValueError(f"{rel!r} passes through a symlink")
    target = (base / rel).resolve()
    if not target.is_relative_to(base):
        raise ValueError(f"{rel!r} resolves outside the repository")
    return base / rel

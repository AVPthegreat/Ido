"""A copy of the repository at the PR head, in a temp dir, made read-only.

The archive is untrusted (it is the PR's code): extraction keeps regular
files and directories only (no symlinks, hard links, devices or FIFOs),
refuses absolute and '..' paths and anything under .git, and stops at a
total size and file count cap. The copy is then chmod'ed read-only; the
sandbox additionally mounts / allowlists it read-only.
"""

from __future__ import annotations

import io
import os
import shutil
import stat
import tarfile
from dataclasses import dataclass
from pathlib import Path

from ido.static_analysis.workspace import safe_relative


class SnapshotError(Exception):
    pass


@dataclass
class Snapshot:
    root: Path
    files: int
    bytes: int


def extract_tarball(
    data: bytes, dest: Path, *, max_bytes: int, max_files: int = 20_000
) -> Snapshot:
    """Extract a GitHub-style tarball (one top-level directory) into dest."""
    dest.mkdir(parents=True, exist_ok=True)
    root_resolved = dest.resolve()
    files = 0
    total = 0
    try:
        tar = tarfile.open(fileobj=io.BytesIO(data), mode="r:*")  # noqa: SIM115
    except tarfile.TarError as exc:
        raise SnapshotError(f"not a tar archive: {exc}") from exc
    with tar:
        for member in tar:
            if not (member.isfile() or member.isdir()):
                continue
            parts = member.name.split("/", 1)
            if len(parts) < 2 or not parts[1].strip("/"):
                continue  # the archive's top-level directory itself
            rel = safe_relative(parts[1].rstrip("/"))
            if rel is None:
                continue
            target = (dest / rel).resolve()
            if not target.is_relative_to(root_resolved):
                continue
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            files += 1
            total += member.size
            if files > max_files:
                raise SnapshotError(f"repository has more than {max_files} files")
            if total > max_bytes:
                raise SnapshotError(f"repository is larger than {max_bytes // 1_000_000} MB")
            src = tar.extractfile(member)
            if src is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with src, target.open("wb") as out:
                shutil.copyfileobj(src, out)
            if member.mode & stat.S_IXUSR:
                target.chmod(0o755)
    return Snapshot(root=dest, files=files, bytes=total)


def fetch_snapshot(
    github: object, repo_full_name: str, sha: str, dest: Path, *, max_bytes: int
) -> Snapshot:
    get_tarball = getattr(github, "get_tarball", None)
    if get_tarball is None:
        raise SnapshotError("this GitHub client cannot download a repository archive")
    try:
        data = get_tarball(repo_full_name, sha, max_bytes=max_bytes * 2)
    except Exception as exc:  # noqa: BLE001 - any download failure: no proof, review goes on
        raise SnapshotError(f"archive download failed: {type(exc).__name__}: {exc}") from exc
    return extract_tarball(data, dest, max_bytes=max_bytes)


def make_read_only(root: Path) -> None:
    for dirpath, dirnames, filenames in os.walk(root):
        for name in filenames:
            p = Path(dirpath, name)
            mode = p.stat().st_mode
            p.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH) | stat.S_IRUSR)
        for name in dirnames:
            Path(dirpath, name).chmod(0o555)
    root.chmod(0o555)


def remove_tree(root: Path) -> None:
    """rmtree that first restores write permission (read-only copies)."""
    if not root.exists():
        return
    for dirpath, dirnames, _ in os.walk(root):
        Path(dirpath).chmod(0o755)
        for name in dirnames:
            p = Path(dirpath, name)
            if not p.is_symlink():
                p.chmod(0o755)
    shutil.rmtree(root, ignore_errors=True)

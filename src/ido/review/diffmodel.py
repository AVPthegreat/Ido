"""Unified-diff parsing into a small hunk model — the ground truth G0 checks
finding anchors against.

Parses the `patch` strings GitHub returns per file in the PR files listing.
Only the new-side line ranges matter for review anchoring; we do not need a
full AST of the diff, just:

  FileDiff.new_path          — path on the PR head side
  FileDiff.hunks[]           — Hunk(new_start, new_lines, header)
  Hunk.changed_new_lines()   — exact new-side line numbers that are + lines

Written by hand (no unidiff dependency): the format is stable and the subset
we consume is small.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_HUNK_RE = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@(.*)")
_NEW_FILE_RE = re.compile(r"^\+\+\+ b/(.+)$", re.MULTILINE)
_OLD_FILE_RE = re.compile(r"^--- (?:a/)?(.+?)(?:\t.*)?$", re.MULTILINE)


@dataclass
class Hunk:
    new_start: int
    new_lines: int  # count of lines on the new side (context + additions)
    header: str
    changed_new_lines: list[int] = field(default_factory=list)  # '+' lines only
    # every body line of the hunk without its +/-/space marker (G0 evidence check)
    lines: list[str] = field(default_factory=list)


@dataclass
class FileDiff:
    new_path: str
    old_path: str
    status: str = "modified"  # added | modified | removed | renamed
    hunks: list[Hunk] = field(default_factory=list)
    additions: int = 0
    deletions: int = 0
    raw: str = ""  # original patch text (kept for LLM prompt rendering)
    # (new-side line number, stripped text) of every '+' line — re-anchoring fuel
    changed_texts: list[tuple[int, str]] = field(default_factory=list)

    def is_new_side_range(self, line_start: int, line_end: int) -> bool:
        """True if [line_start, line_end] falls inside one changed hunk's new side.

        A finding may point at context lines within a hunk (the bug is visible
        around the edit), but must not point outside every hunk — that anchor
        cannot be positioned on GitHub and likely hallucinated.
        """
        if line_end < line_start:
            return False
        for hunk in self.hunks:
            hunk_end = hunk.new_start + hunk.new_lines - 1
            if line_start >= hunk.new_start and line_end <= hunk_end:
                return True
        return False

    def all_changed_new_lines(self) -> set[int]:
        lines: set[int] = set()
        for hunk in self.hunks:
            lines.update(hunk.changed_new_lines)
        return lines


def parse_patch(patch: str, *, status: str = "modified", new_path: str | None = None) -> FileDiff:
    """Parse one file's unified-diff patch string (GitHub `files[].patch`)."""
    if new_path is None:
        m = _NEW_FILE_RE.search(patch)
        if not m:
            raise ValueError(f"patch has no +++ header, cannot determine path: {patch[:80]!r}")
        new_path = m.group(1).strip()
    m_old = _OLD_FILE_RE.search(patch)
    old_path = m_old.group(1).strip() if m_old else new_path

    fd = FileDiff(new_path=new_path, old_path=old_path, status=status, raw=patch)
    current: Hunk | None = None
    new_line = 0

    for raw in patch.splitlines():
        if raw.startswith("@@"):
            m = _HUNK_RE.match(raw)
            if not m:
                raise ValueError(f"malformed hunk header: {raw!r}")
            current = Hunk(
                new_start=int(m.group(1)),
                new_lines=int(m.group(2)) if m.group(2) is not None else 1,
                header=raw,
            )
            fd.hunks.append(current)
            new_line = current.new_start
            continue
        if current is None:
            continue  # preamble (diff --git / index / +++ / ---)
        if not raw.startswith("\\"):
            current.lines.append(raw[1:] if raw[:1] in ("+", "-", " ") else raw)
        if raw.startswith("+"):
            current.changed_new_lines.append(new_line)
            fd.changed_texts.append((new_line, raw[1:].strip()))
            fd.additions += 1
            new_line += 1
        elif raw.startswith("-"):
            fd.deletions += 1
        elif raw.startswith("\\"):  # "\ No newline at end of file"
            continue
        else:  # context line
            new_line += 1
    return fd


def parse_files(files: list[dict]) -> list[FileDiff]:
    """Parse GitHub PR-files response items: [{filename, status, patch?}, ...].

    Files without a patch (binary, too large) are skipped — they cannot be
    reviewed inline and must not crash the pipeline.
    """
    out: list[FileDiff] = []
    for item in files:
        patch = item.get("patch")
        if not patch:
            continue
        try:
            parsed = parse_patch(
                patch, status=item.get("status", "modified"), new_path=item["filename"]
            )
        except (KeyError, ValueError):
            continue
        if not parsed.hunks:
            continue  # patch text with no hunks is malformed/useless
        out.append(parsed)
    return out


def total_changed_lines(files: list[FileDiff]) -> int:
    return sum(f.additions + f.deletions for f in files)

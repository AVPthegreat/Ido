"""Surrounding code: a budgeted, read-only window of the head file around each hunk.

A unified diff shows three context lines. Many real bugs need a little more:
the function signature above the hunk, the guard a few lines below it, the
variable the edited line uses. Measured on real_v2's tuning split, reviewers
missed bugs whose meaning sat 5-30 lines from the edit (a removed check whose
callers are just below, an option dropped from a destructuring whose use is
further down).

This module fetches each changed file at the PR head (one contents call per
file, the same call `.ido.yml` loading uses) and renders the lines just
outside each hunk, numbered with new-side line numbers, as an extra
untrusted block. Rules:

- read-only: findings must still anchor inside a diff hunk (G0 unchanged);
  quotes taken from these lines count as evidence (they are real head code);
- budgeted: `window` lines above and below each hunk, at most `max_lines`
  lines per review in total (files in diff order), so cost stays bounded;
- lines inside a hunk are not repeated (the diff already shows them);
- any fetch error, a removed file or a binary file is skipped: context
  enrichment must never fail a review.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from ido.review.content_cache import fetch_text
from ido.review.diffmodel import FileDiff

logger = logging.getLogger("ido.surrounding")

MAX_LINE_CHARS = 240  # a minified line must not blow the budget


@dataclass
class SurroundingFile:
    path: str
    rendered: str  # numbered lines + gap markers, for the prompt
    lines: list[str] = field(default_factory=list)  # raw text of the shown lines (evidence)
    numbers: list[int] = field(default_factory=list)  # new-side line numbers shown


def _hunk_ranges(fdiff: FileDiff) -> list[tuple[int, int]]:
    return [(h.new_start, h.new_start + max(h.new_lines, 1) - 1) for h in fdiff.hunks]


def window_lines(fdiff: FileDiff, total: int, window: int) -> list[int]:
    """New-side line numbers (1-based) within `window` of a hunk but outside every hunk."""
    hunks = _hunk_ranges(fdiff)
    inside: set[int] = set()
    for lo, hi in hunks:
        inside.update(range(lo, hi + 1))
    wanted: set[int] = set()
    for lo, hi in hunks:
        wanted.update(range(max(1, lo - window), lo))
        wanted.update(range(hi + 1, min(total, hi + window) + 1))
    return sorted(n for n in wanted if n not in inside and 1 <= n <= total)


def render_file(fdiff: FileDiff, content: str, window: int, budget: int) -> SurroundingFile | None:
    text_lines = content.splitlines()
    numbers = window_lines(fdiff, len(text_lines), window)[: max(budget, 0)]
    if not numbers:
        return None
    hunk_starts = {lo: hi for lo, hi in _hunk_ranges(fdiff)}
    out: list[str] = []
    shown: list[str] = []
    prev = None
    for n in numbers:
        if prev is not None and n != prev + 1:
            # the gap is either a diff hunk (shown above) or lines outside the window
            hunk = next((lo for lo in hunk_starts if prev < lo <= n), None)
            out.append(
                f"   ...| (diff hunk at line {hunk}, shown in the diff)"
                if hunk is not None
                else "   ...|"
            )
        line = text_lines[n - 1]
        if len(line) > MAX_LINE_CHARS:
            line = line[:MAX_LINE_CHARS] + " ..."
        out.append(f"{n:>6}| {line}")
        shown.append(line)
        prev = n
    return SurroundingFile(
        path=fdiff.new_path, rendered="\n".join(out), lines=shown, numbers=list(numbers)
    )


def build_surrounding(
    github: Any,
    repo_full_name: str,
    ref: str,
    files: list[FileDiff],
    *,
    window: int,
    max_lines: int,
) -> list[SurroundingFile]:
    """Fetch each changed file at `ref` and render the window around its hunks."""
    out: list[SurroundingFile] = []
    left = max_lines
    for fdiff in files:
        if left <= 0:
            break
        if fdiff.status == "removed":
            continue
        try:
            # shared per-commit cache: repo context reads the same files
            content, _cached = fetch_text(github, repo_full_name, fdiff.new_path, ref)
        except Exception:  # noqa: BLE001 - enrichment never fails a review
            logger.info("surrounding code: could not fetch %s, skipping", fdiff.new_path)
            continue
        if not isinstance(content, str) or "\x00" in content[:2048]:
            continue
        rendered = render_file(fdiff, content, window, left)
        if rendered is None:
            continue
        out.append(rendered)
        left -= len(rendered.lines)
    return out


def evidence_text(surrounding: list[SurroundingFile]) -> dict[str, str]:
    """{path: joined raw lines} for the G0 evidence check."""
    return {s.path: "\n".join(s.lines) for s in surrounding}


def attach_surrounding(ctx: Any, github: Any, repo_full_name: str, head_sha: str) -> int:
    """Fill ctx.surrounding when IDO_CONTEXT_SURROUNDING_LINES > 0. Returns lines added."""
    from ido.core.config import get_settings

    settings = get_settings()
    if settings.context_surrounding_lines <= 0 or settings.static_only or not ctx.included:
        return 0
    ctx.surrounding = build_surrounding(
        github,
        repo_full_name,
        head_sha,
        ctx.included,
        window=settings.context_surrounding_lines,
        max_lines=settings.context_surrounding_max_lines,
    )
    return sum(len(s.lines) for s in ctx.surrounding)

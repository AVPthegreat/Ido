"""G1: anchor & staleness checks (plan Section 9, Phase 2).

The race: between fetching the diff and posting, the author force-pushes or
adds a commit. Comments anchored to the old SHA either misposition (422 from
GitHub) or — worse — silently attach to the wrong lines.

Flow in the pipeline, right before posting:
  1. re-fetch PR head; if unchanged → nothing to do
  2. changed → re-fetch files, then per postable finding:
       a. exact anchor still inside a hunk of the same file → keep
       b. fuzzy: an evidence quote (or distinctive title word set) matches a
          changed line's content → re-anchor to that line
       c. otherwise → drop (stored, audited, never posted)
  3. GitHub 422 (stale position despite everything) → re-anchor once from
     the freshest files, retry the post once, then degrade gracefully.

Dropped findings are marked rejected with reason "stale anchor: …" — they
remain in the DB for eval.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ido.review.diffmodel import FileDiff
from ido.verify.gate import _WORD_RE, GatedFinding, _hunk_header_for


@dataclass
class ReanchorOutcome:
    kept: list[GatedFinding] = field(default_factory=list)
    reanchored: list[GatedFinding] = field(default_factory=list)
    dropped: list[tuple[GatedFinding, str]] = field(default_factory=list)

    @property
    def stale(self) -> bool:
        return bool(self.reanchored or self.dropped)


def _distinctive_words(text: str, limit: int = 6) -> set[str]:

    return set(_WORD_RE.findall(text.lower())[:limit])


def _fuzzy_match_line(fdiff: FileDiff, g: GatedFinding) -> int | None:
    """Find the new-side line a finding most plausibly refers to now."""
    quotes = [q.strip() for q in g.draft.evidence if q and q.strip()]
    for line_no, text in fdiff.changed_texts:
        for quote in quotes:
            if len(quote) >= 8 and quote[:60] in text:
                return line_no
    # fall back to title vocabulary density over changed lines
    wanted = _distinctive_words(g.draft.title)
    best_line: int | None = None
    best_score = 0
    for line_no, text in fdiff.changed_texts:
        words = set(text.lower().split())
        score = len(wanted & words)
        if score > best_score:
            best_score = score
            best_line = line_no
    if best_line is not None and best_score >= 2:
        return best_line
    return None


def reanchor(
    gated: list[GatedFinding],
    current_files: list[FileDiff],
    *,
    current_head_sha: str,
) -> ReanchorOutcome:
    """Re-anchor postable findings against the freshest diff state."""
    outcome = ReanchorOutcome()
    by_path = {f.new_path: f for f in current_files}

    for g in gated:
        fdiff = by_path.get(g.draft.file_path)
        if fdiff is None:
            outcome.dropped.append((g, "file no longer in diff"))
            continue
        # a. exact anchor still valid
        header = _hunk_header_for(fdiff, g.draft.line_start, g.draft.line_end)
        if header is not None:
            g.hunk_header = header
            outcome.kept.append(g)
            continue
        # b. fuzzy re-anchor
        new_line = _fuzzy_match_line(fdiff, g)
        if new_line is None:
            outcome.dropped.append((g, "anchor stale, no fuzzy match"))
            continue
        updates = {
            "line_start": new_line,
            "line_end": new_line + max(g.draft.line_end - g.draft.line_start, 0),
        }
        g.draft = g.draft.__class__(**{**g.draft.model_dump(), **updates})
        g.hunk_header = _hunk_header_for(fdiff, new_line, new_line) or g.hunk_header
        outcome.reanchored.append(g)
    return outcome

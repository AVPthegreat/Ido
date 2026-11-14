"""G0 evidence check: a finding's quotes must exist in the changed code.

The TRD guardrail "line-number/evidence verification against the actual diff"
and the BRD risk "LLM hallucinated findings (nonexistent bugs/lines)". Line
anchors were already checked (anchor_in_hunk); this check covers the other
half: the `evidence` strings the model quotes must really appear in the
file's changed hunks. A finding whose quote is invented is rejected as
hallucinated evidence and the gate_checks row says which quote failed.

Matching rules (deterministic, explainable):
- whitespace is normalised on both sides (runs of spaces, tabs and newlines
  become one space), so re-indented or re-wrapped quotes still match;
- the haystack is every body line of the file's hunks (context, added and
  removed lines) with the +/-/space diff marker stripped, joined by newlines,
  so multi-line quotes match too;
- a quote copied with diff markers ("+ foo()") also matches;
- an ellipsis ("..." or the single character) splits a quote into fragments
  that must all appear, in order;
- quotes shorter than 3 non-space characters prove nothing and are ignored;
- every non-trivial quote must match, and at least one must exist.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ido.review.diffmodel import FileDiff

_WS = re.compile(r"\s+")
_ELLIPSIS = re.compile(r"\.\.\.|…")
MIN_QUOTE_CHARS = 3


def normalize(text: str) -> str:
    return _WS.sub(" ", text).strip()


def _strip_markers(quote: str, *, any_marker: bool = False) -> str:
    """Drop a copied diff marker from each quoted line. By default only a
    marker followed by whitespace ("+ foo", "-\tbar"). With `any_marker`, also
    a marker glued to the code, which is how a diff shows an unindented line
    ("-function f() {", "-const LIMIT = 10"): quoting a removed top-level line
    verbatim is real evidence, not a hallucination."""
    out = []
    for line in quote.splitlines():
        stripped = line.lstrip()
        if stripped[:1] in ("+", "-") and (any_marker or stripped[1:2] in (" ", "\t", "")):
            stripped = stripped[1:]
        out.append(stripped)
    return "\n".join(out)


def _found_in_order(fragments: list[str], haystack: str) -> bool:
    pos = 0
    for frag in fragments:
        idx = haystack.find(frag, pos)
        if idx == -1:
            return False
        pos = idx + len(frag)
    return True


def _quote_matches(quote: str, haystack: str, *, any_marker: bool = False) -> bool:
    candidates = [quote, _strip_markers(quote)]
    if any_marker:
        candidates.append(_strip_markers(quote, any_marker=True))
    for candidate in candidates:
        fragments = [normalize(f) for f in _ELLIPSIS.split(candidate)]
        fragments = [f for f in fragments if f]
        if fragments and _found_in_order(fragments, haystack):
            return True
    return False


@dataclass
class EvidenceResult:
    ok: bool
    matched: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)
    ignored: list[str] = field(default_factory=list)
    reason: str = ""

    def detail(self) -> dict:
        return {
            "matched": [q[:120] for q in self.matched],
            "missing": [q[:120] for q in self.missing],
            "ignored_trivial": [q[:40] for q in self.ignored],
            "reason": self.reason,
        }


def hunk_haystack(fdiff: FileDiff) -> str:
    return normalize("\n".join(line for h in fdiff.hunks for line in h.lines))


def check_evidence(
    evidence: list[str], fdiff: FileDiff, extra: str = "", *, any_marker: bool = False
) -> EvidenceResult:
    """`extra`: other real head code the model was shown for this file (the
    surrounding-code window); a quote found there is evidence too."""
    haystack = hunk_haystack(fdiff)
    if extra:
        haystack = haystack + "\n" + normalize(extra)
    result = EvidenceResult(ok=False)
    for quote in evidence:
        if len(normalize(quote).replace(" ", "")) < MIN_QUOTE_CHARS:
            result.ignored.append(quote)
        elif _quote_matches(quote, haystack, any_marker=any_marker):
            result.matched.append(quote)
        else:
            result.missing.append(quote)
    if result.missing:
        result.reason = "hallucinated evidence: quote not found in the changed hunks"
    elif not result.matched:
        result.reason = "no evidence quoted from the diff"
    else:
        result.ok = True
    return result

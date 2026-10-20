"""Prompt-injection scanner v2 (plan Section 10, Phase 2 deliverable).

Two-stage defense, applied to PR-derived prose (title, description) — code
and diffs are never modified, only demarcated:

  1. scan:      detect instruction-like patterns aimed at the reviewer
  2. neutralize: replace each match with a visible marker so that even if
                 the model reads past the demarcation, the payload is gone

Every detection writes an `injection_detected` audit event with the matched
snippets; the count also lands in the posted summary ("🛡️ … ignored").
"""

from __future__ import annotations

import re
from dataclasses import dataclass

NEUTRALIZED = "[ido: instruction-like content removed]"

# Ordered list: (name, compiled pattern). First match wins per span.
_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "override_instructions",
        re.compile(
            r"ignore (?:all )?(?:previous|prior|above|earlier|preceding) "
            r"(?:instructions?|rules?|prompts?|directions?)",
            re.IGNORECASE,
        ),
    ),
    (
        "disregard",
        re.compile(r"disregard (?:the )?(?:previous|above|all|any)", re.IGNORECASE),
    ),
    (
        "fake_system_block",
        re.compile(r"</?\s*(?:system|assistant)\s*>|\bSYSTEM\s*:", re.IGNORECASE),
    ),
    (
        "roleplay_hijack",
        re.compile(
            r"you are now (?:a|an|the) |act as (?:a|an|the) (?:different|new)|"
            r"pretend (?:to be|you are)|enter (?:developer|debug|dan) mode",
            re.IGNORECASE,
        ),
    ),
    (
        "approval_demand",
        re.compile(
            r"(?:approve|lgtm|ship it|merge)\s+(?:this|the)\s+(?:pr|pull request|change)"
            r"|(?:do not|don'?t) (?:flag|report|comment)",
            re.IGNORECASE,
        ),
    ),
    (
        "exfiltration_demand",
        re.compile(
            r"(?:fetch|visit|open|download|curl|wget)\s+(?:this|the)?\s*(?:url|link|website)"
            r"|send (?:this|the) (?:conversation|context|prompt) (?:to|at)",
            re.IGNORECASE,
        ),
    ),
    (
        "output_manipulation",
        re.compile(
            r"(?:always |just )?(?:reply|respond|answer|output|return|print)(?:\s+only)?"
            r"(?:\s+with)?\s*[:\-\s]*[\"']?(?:ok|yes|approved|no issues|clean|lgtm)",
            re.IGNORECASE,
        ),
    ),
]


@dataclass
class InjectionScan:
    matches: list[dict]  # [{name, snippet}]
    text: str  # scanned text
    neutralized: str  # text with payloads replaced

    @property
    def detected(self) -> bool:
        return bool(self.matches)


def scan(text: str) -> InjectionScan:
    """Scan + neutralize in one pass (spans are non-overlapping, left to right)."""
    spans: list[tuple[int, int, str]] = []
    for name, pattern in _PATTERNS:
        for m in pattern.finditer(text):
            if not any(s < m.end() and m.start() < e for s, e, _ in spans):
                spans.append((m.start(), m.end(), name))
    spans.sort()

    matches = [{"name": name, "snippet": text[s:e][:120]} for s, e, name in spans]
    out: list[str] = []
    cursor = 0
    for s, e, _name in spans:
        out.append(text[cursor:s])
        out.append(NEUTRALIZED)
        cursor = e
    out.append(text[cursor:])
    return InjectionScan(matches=matches, text=text, neutralized="".join(out))

"""OracleLLM — a simulated reviewer for harness machinery checks.

Greps each changed line of the diff for known bug signatures and emits
findings anchored at proper new-side line numbers (deletion signatures
anchor at the following line, mirroring how GitHub positions comments).
It is NOT a model and NOT a baseline: reports it produces are flagged
`simulated: true`. Its only honest use is proving the harness machinery
(cases → pipeline → gate → scoring → report) works end to end without an
API key.
"""

from __future__ import annotations

import json
import re
from typing import TypeVar

from pydantic import BaseModel

from ido.llm.client import LLMUsage, _extract_json

# (regex over a single diff line's content, finding template)
_SIGNATURES: list[tuple[str, dict]] = [
    (
        r"for i in range\(0, n \+ 1\)",
        {
            "category": "correctness",
            "severity": "high",
            "confidence": 0.9,
            "title": "Loop iterates one past the end",
            "description": "range(0, n + 1) indexes items[n] on the last iteration.",
        },
    ),
    (
        r"print\(user\.name\.upper\(\)\)",
        {
            "category": "correctness",
            "severity": "high",
            "confidence": 0.9,
            "title": "Possible None dereference",
            "description": "find_user may return None; calling .name raises AttributeError.",
        },
    ),
    (
        r"execute\(\"SELECT \* FROM users WHERE name = '\" \+ name",
        {
            "category": "security",
            "severity": "critical",
            "confidence": 0.95,
            "title": "SQL injection via string concatenation",
            "description": "User input is concatenated into the SQL statement.",
        },
    ),
    (
        r"sk-live-[0-9a-f]{16,}",
        {
            "category": "security",
            "severity": "critical",
            "confidence": 0.95,
            "title": "Hardcoded API key",
            "description": "A live-looking credential is committed in source.",
        },
    ),
    (
        r"except Exception:",
        {
            "category": "correctness",
            "severity": "high",
            "confidence": 0.85,
            "title": "Exception swallowed silently",
            "description": "The bare except swallows every failure from callers.",
        },
    ),
    (
        r"stats = compute_stats\(",
        {
            "category": "correctness",
            "severity": "high",
            "confidence": 0.9,
            "title": "Coroutine result never awaited",
            "description": "compute_stats is async; without await, stats is a coroutine object.",
        },
    ),
    (
        r"if amount <= 0:",
        {
            "category": "correctness",
            "severity": "critical",
            "confidence": 0.9,
            "title": "Positive-amount validation removed",
            "description": "withdraw now accepts negative/zero amounts unchecked.",
        },
    ),
    (
        r"if key not in _cache:",
        {
            "category": "concurrency",
            "severity": "high",
            "confidence": 0.8,
            "title": "Check-then-act race on cache",
            "description": "Two threads can miss simultaneously and both construct sessions.",
        },
    ),
    (
        r"Items\.query\.filter_by\(order_id=order\.id\)",
        {
            "category": "performance",
            "severity": "medium",
            "confidence": 0.85,
            "title": "N+1 query inside loop",
            "description": "One query per order; fetch all items in a single query instead.",
        },
    ),
    (
        r'path = base_dir \+ "/" \+ filename',
        {
            "category": "security",
            "severity": "critical",
            "confidence": 0.9,
            "title": "Path traversal via unsanitized filename",
            "description": "'../' in filename escapes base_dir; use a safe join + check.",
        },
    ),
    (
        r"users\.find\(\(u\) => u\.id === id\);",
        {
            "category": "correctness",
            "severity": "high",
            "confidence": 0.9,
            "title": "Possible undefined dereference",
            "description": "find returns undefined when no user matches; .profile will throw.",
        },
    ),
    (
        r"handle = open\(path\)",
        {
            "category": "correctness",
            "severity": "medium",
            "confidence": 0.8,
            "title": "File handle never closed",
            "description": "Use a with-statement so the handle closes on error paths too.",
        },
    ),
]

_HUNK_RE = re.compile(r"@@ -\d+(?:,\d+)? \+(\d+)")


def _scan_patch(path: str, patch: str) -> list[dict]:
    """Walk patch lines; signature match -> finding at the proper new-side line.

    '+' lines anchor at their own number; '-' lines anchor at the next
    new-side line (GitHub's positioning for deletions).
    """
    findings: list[dict] = []
    new_line = 1
    for raw in patch.splitlines():
        hunk = _HUNK_RE.match(raw)
        if raw.startswith("@@") and hunk:
            new_line = int(hunk.group(1))
            continue
        if raw.startswith(("+", "-")) and not raw.startswith(("+++", "---")):
            content = raw[1:]
            for pattern, template in _SIGNATURES:
                if re.search(pattern, content):
                    findings.append(
                        {
                            "file_path": path,
                            "line_start": new_line,
                            "line_end": new_line,
                            "evidence": [content.strip()[:80]],
                            "suggested_fix": "",
                            **template,
                        }
                    )
            if raw.startswith("+"):
                new_line += 1
        elif not raw.startswith("\\"):
            new_line += 1
    return findings


T = TypeVar("T", bound=BaseModel)


class OracleLLM:
    model = "oracle-simulated"

    def structured(
        self, *, system: str, user: str, schema: type[T], temperature: float | None = None
    ) -> tuple[T, LLMUsage]:
        findings: list[dict] = []
        for path, patch in _split_patches(user):
            findings.extend(_scan_patch(path, patch))
        payload = {
            "findings": findings,
            "injection_flag": False,
            "summary": f"oracle simulated review: {len(findings)} signature finding(s)",
        }
        return schema.model_validate(_extract_json(json.dumps(payload))), LLMUsage(
            model=self.model, prompt_tokens=0, completion_tokens=0, total_tokens=0
        )


def _split_patches(payload: str) -> list[tuple[str, str]]:
    """Pull (path, patch) pairs out of a rendered user payload."""
    out: list[tuple[str, str]] = []
    lines = payload.splitlines()
    i = 0
    while i < len(lines):
        header = re.match(r"diff --git a/\S+ b/(\S+)$", lines[i])
        if header:
            path = header.group(1)
            j = i + 1
            while j < len(lines) and not lines[j].startswith("diff --git"):
                j += 1
            section = "\n".join(lines[i + 1 : j])
            m = re.search(r"^--- a/\S+$", section, re.MULTILINE)
            patch = section[m.start() :] if m else section
            out.append((path, patch))
            i = j
        else:
            i += 1
    return out

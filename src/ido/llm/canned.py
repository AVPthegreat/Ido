"""Canned FakeLLM payloads — offline demos and smoke tests.

`ido review-local --fake` runs the whole pipeline with this response, no API
key, no network. Keep the anchors in sync with whatever diff you demo
against (see tests/fixtures for matching diffs).
"""

from __future__ import annotations

from ido.llm.client import FakeLLM

CANNED_REVIEWER_RESPONSE = {
    "findings": [
        {
            "file_path": "src/example.py",
            "line_start": 1,
            "line_end": 1,
            "category": "correctness",
            "severity": "medium",
            "title": "Canned demo finding",
            "description": (
                "This is a canned response for offline demos (ido review-local --fake)."
            ),
            "evidence": ["def demo():"],
            "suggested_fix": "Replace me with a real LLM for actual review.",
            "confidence": 0.7,
        }
    ],
    "injection_flag": False,
    "summary": "Canned offline review — configure a real LLM for actual findings.",
}


def CANNED_REVIEWER() -> FakeLLM:  # noqa: N802 - reads as a constructor
    return FakeLLM([CANNED_REVIEWER_RESPONSE])

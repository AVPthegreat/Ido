"""ProofAgent: one LLM call that writes a failing test for one finding."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from ido.llm.client import LLMClient
from ido.llm.prompts import load_prompt
from ido.llm.schema import LLMUsage
from ido.proof.vet import vet_js_test, vet_python_test, vet_test_code
from ido.review.context import wrap_untrusted

PROMPT_NAME = "proof"
MAX_TEST_CHARS = 6000
MAX_SOURCE_CHARS = 24_000
MAX_LAYOUT_ENTRIES = 150


class ProofDraft(BaseModel):
    can_prove: bool = False
    language: Literal["python", "javascript", "typescript"] = "python"
    test_code: str = Field(default="", max_length=20_000)
    expected_exception: str = Field(default="AssertionError", max_length=80)
    explanation: str = Field(default="", max_length=2000)


class FindingBrief(BaseModel):
    key: str
    file_path: str
    line_start: int
    line_end: int
    severity: str
    category: str
    title: str
    description: str
    evidence: list[str] = Field(default_factory=list)


def _numbered(source: str, start: int, end: int) -> str:
    lines = source.splitlines()
    out = [f"{i:>5}{'>' if start <= i <= end else ' '} {ln}" for i, ln in enumerate(lines, 1)]
    text = "\n".join(out)
    if len(text) <= MAX_SOURCE_CHARS:
        return text
    # long file: keep a window around the finding
    lo = max(0, start - 150)
    hi = min(len(lines), end + 150)
    return "\n".join(out[lo:hi])[:MAX_SOURCE_CHARS]


def build_user_prompt(brief: FindingBrief, *, language: str, source: str, layout: list[str]) -> str:
    finding = (
        f"key: {brief.key}\n"
        f"file: {brief.file_path} (lines {brief.line_start}-{brief.line_end})\n"
        f"severity: {brief.severity} · category: {brief.category}\n"
        f"title: {brief.title}\n"
        f"claim: {brief.description}\n"
        "evidence:\n" + "\n".join(f"  {q}" for q in brief.evidence[:6])
    )
    shown = layout[:MAX_LAYOUT_ENTRIES]
    more = f"\n... and {len(layout) - len(shown)} more" if len(layout) > len(shown) else ""
    return "\n\n".join(
        [
            f"LANGUAGE: {language}",
            "FINDING (from Ido's reviewers):\n" + wrap_untrusted("finding", finding),
            "REPOSITORY FILES AT THE PR HEAD (paths from the root):\n"
            + wrap_untrusted("layout", "\n".join(shown) + more),
            f"SOURCE OF {brief.file_path} AT THE PR HEAD ('>' marks the reported lines):\n"
            + wrap_untrusted(brief.file_path, _numbered(source, brief.line_start, brief.line_end)),
            "Write the test now.",
        ]
    )


def write_proof(
    client: LLMClient,
    brief: FindingBrief,
    *,
    language: str,
    source: str,
    layout: list[str],
) -> tuple[ProofDraft, LLMUsage, str]:
    """Ask the model for a test. Returns (draft, usage, prompt_version)."""
    system, version = load_prompt(PROMPT_NAME)
    user = build_user_prompt(brief, language=language, source=source, layout=layout)
    draft, usage = client.structured(system=system, user=user, schema=ProofDraft, temperature=0.0)
    return draft, usage, version


def check_draft(draft: ProofDraft, language: str) -> str:
    """'' when the draft is runnable, else why it is not.

    Runnable is not postable: see ido.proof.vet.vet_test_code."""
    if not draft.can_prove:
        return "the model could not write an isolated test: " + (
            draft.explanation.strip()[:200] or "no reason given"
        )
    code = draft.test_code.strip()
    if not code:
        return "the model returned an empty test"
    if len(code) > MAX_TEST_CHARS:
        return f"the test is longer than {MAX_TEST_CHARS} characters"
    if "```" in code:
        return "the test contains a markdown fence"
    if draft.language != language:
        return f"the test is {draft.language}, the finding's file is {language}"
    if "\x00" in code:
        return "the test contains a NUL byte"
    return ""


# Which tests may be POSTED is decided by ido.proof.vet (a small grammar over
# the parsed test); a refused test still runs, its code is just never posted.
__all__ = [
    "FindingBrief",
    "ProofDraft",
    "build_user_prompt",
    "check_draft",
    "vet_js_test",
    "vet_python_test",
    "vet_test_code",
    "write_proof",
]

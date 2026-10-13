"""Structured output contracts for LLM calls (plan Section 8.1).

Every agent returns pydantic-validated objects — no free-text parsing. The
same enums back the DB columns, so an invalid value cannot reach storage.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator

from ido.db.models import FindingCategory, FindingSeverity

MAX_TITLE = 120
MAX_DESCRIPTION = 2000
MAX_EVIDENCE_ITEMS = 6
MAX_FIX = 2000


class FindingDraft(BaseModel):
    """One candidate issue found by an agent — pre-gate, untrusted until G0."""

    file_path: str = Field(min_length=1, max_length=500)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    category: FindingCategory
    severity: FindingSeverity
    title: str = Field(min_length=3, max_length=MAX_TITLE)
    description: str = Field(min_length=1, max_length=MAX_DESCRIPTION)
    evidence: list[str] = Field(default_factory=list, max_length=MAX_EVIDENCE_ITEMS)
    suggested_fix: str = Field(default="", max_length=MAX_FIX)
    confidence: float = Field(ge=0.0, le=1.0)

    @field_validator("line_end")
    @classmethod
    def line_order(cls, v: int, info) -> int:  # noqa: ANN001 - pydantic info
        start = info.data.get("line_start")
        if start is not None and v < start:
            raise ValueError("line_end must be >= line_start")
        return v


class ReviewerOutput(BaseModel):
    """ReviewerAgent v1 response contract."""

    findings: list[FindingDraft] = Field(default_factory=list, max_length=32)
    injection_flag: bool = False  # model saw instruction-like content in untrusted blocks
    summary: str = Field(default="", max_length=4000)


class LLMUsage(BaseModel):
    model: str = ""
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    cached: bool = False

    def cost_dict(self) -> dict[str, int | str | bool]:
        return self.model_dump()

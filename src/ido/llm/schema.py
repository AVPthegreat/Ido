"""Structured output contracts for LLM calls (plan Section 8.1).

Every agent returns pydantic-validated objects — no free-text parsing. The
same enums back the DB columns, so an invalid value cannot reach storage.
"""

from __future__ import annotations

from pydantic import BaseModel, Field, field_validator
from pydantic.json_schema import JsonDict

from ido.db.models import FindingCategory, FindingSeverity

MAX_TITLE = 120
MAX_DESCRIPTION = 2000
MAX_EVIDENCE_ITEMS = 6
MAX_FIX = 2000
# Fields that hold code. salvage() (ido.llm.client) never cuts one: a cut patch or
# fix is broken code that could reach `git apply` or a suggestion block. Over its
# limit such a field is dropped to its default ("" = no fix / "no safe fix"); a
# list of quotes keeps whole quotes only (review of PR #47).
CODE_FIELD: JsonDict = {"ido_code": True}


class FindingDraft(BaseModel):
    """One candidate issue found by an agent — pre-gate, untrusted until G0."""

    file_path: str = Field(min_length=1, max_length=500)
    line_start: int = Field(ge=1)
    line_end: int = Field(ge=1)
    category: FindingCategory
    severity: FindingSeverity
    title: str = Field(min_length=3, max_length=MAX_TITLE)
    description: str = Field(min_length=1, max_length=MAX_DESCRIPTION)
    evidence: list[str] = Field(
        default_factory=list, max_length=MAX_EVIDENCE_ITEMS, json_schema_extra=CODE_FIELD
    )
    suggested_fix: str = Field(default="", max_length=MAX_FIX, json_schema_extra=CODE_FIELD)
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
    cost_usd: float = 0.0  # computed by ido.llm.pricing; 0 for cache hits and fakes
    latency_ms: float = 0.0
    calls: int = 0  # provider round-trips behind this result (repair re-ask = 2)
    repaired: bool = False  # the first answer broke the contract; trimming or the re-ask fixed it
    degraded: bool = False  # both answers broke the contract: empty result returned
    # list items (findings, verdicts, ...) salvage() had to drop from the answer that
    # was used: the result is incomplete even when it is not "degraded"
    dropped_items: int = 0

    def __add__(self, other: LLMUsage) -> LLMUsage:
        return LLMUsage(
            model=self.model or other.model,
            prompt_tokens=self.prompt_tokens + other.prompt_tokens,
            completion_tokens=self.completion_tokens + other.completion_tokens,
            total_tokens=self.total_tokens + other.total_tokens,
            cached=self.cached and other.cached,
            cost_usd=self.cost_usd + other.cost_usd,
            latency_ms=self.latency_ms + other.latency_ms,
            calls=self.calls + other.calls,
            repaired=self.repaired or other.repaired,
            degraded=self.degraded or other.degraded,
            dropped_items=self.dropped_items + other.dropped_items,
        )

    def cost_dict(self) -> dict[str, int | str | bool]:
        return self.model_dump()


# --- Phase 4 multi-agent pipeline contracts --------------------------------

TRIAGE_TYPES = ("code", "docs", "config", "mixed")
SPECIALIST_ROLES = ("correctness", "security", "concurrency", "performance", "tests", "style")
VERDICTS = ("CONFIRMED", "PLAUSIBLE", "REJECTED")


class TriageOutput(BaseModel):
    """TriageAgent: cheap classification + specialist selection."""

    pr_type: str = "code"
    risk_areas: list[str] = Field(default_factory=list, max_length=10)
    run_specialists: list[str] = Field(default_factory=list)
    injection_flag: bool = False

    @field_validator("pr_type")
    @classmethod
    def _type(cls, v: str) -> str:
        if v not in TRIAGE_TYPES:
            raise ValueError(f"pr_type must be one of {TRIAGE_TYPES}")
        return v

    @field_validator("run_specialists")
    @classmethod
    def _roles(cls, v: list[str]) -> list[str]:
        unknown = [r for r in v if r not in SPECIALIST_ROLES]
        if unknown:
            raise ValueError(f"unknown specialists: {unknown}")
        return v


class VerdictItem(BaseModel):
    index: int = Field(ge=1)
    verdict: str
    justification: str = Field(default="", max_length=1000)

    @field_validator("verdict")
    @classmethod
    def _verdict(cls, v: str) -> str:
        v = v.upper().strip()
        if v not in VERDICTS:
            raise ValueError(f"verdict must be one of {VERDICTS}")
        return v


class VerifierOutput(BaseModel):
    """G2 skeptical verifier: one batched call over all G0 survivors."""

    verdicts: list[VerdictItem] = Field(default_factory=list, max_length=32)


class JudgeDecision(BaseModel):
    external_key: str = Field(min_length=2, max_length=20)
    post: bool = True
    severity: str | None = None
    soften: bool = False

    @field_validator("severity")
    @classmethod
    def _sev(cls, v: str | None) -> str | None:
        if v is None:
            return v
        if v not in FindingSeverity._value2member_map_:
            raise ValueError(f"severity must be one of {list(FindingSeverity)}")
        return v


class JudgeOutput(BaseModel):
    """JudgeAgent: merge/rank/final say. Code still enforces the budget."""

    summary: str = Field(default="", max_length=4000)
    decisions: list[JudgeDecision] = Field(default_factory=list, max_length=32)


class PatchOutput(BaseModel):
    """Fix generator: one minimal unified diff for one file.

    An empty patch is the prompt's documented "no safe fix" answer, so it must
    validate (it used to fail the schema twice and crash the fix job without
    telling the developer anything).
    """

    patch: str = Field(default="", max_length=20000, json_schema_extra=CODE_FIELD)

"""Structured output contracts for the production-fix model calls."""

from __future__ import annotations

from pydantic import BaseModel, Field


class ProdFixOutput(BaseModel):
    """Root cause, one minimal patch for one file, and a regression test.

    An empty patch is the documented "no safe fix" answer.
    """

    root_cause: str = Field(default="", max_length=2000)
    file_path: str = Field(default="", max_length=500)
    patch: str = Field(default="", max_length=20000)
    test_path: str = Field(default="", max_length=300)
    test_code: str = Field(default="", max_length=20000)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)


class FixVerdict(BaseModel):
    """The independent verifier's view of a proposed production fix."""

    agrees: bool = False
    reason: str = Field(default="", max_length=1000)

"""ReviewerAgent v1 — the whole brain of the vertical slice (plan 8.2).

One model, one structured call: budgeted diff + PR metadata (untrusted-wrapped)
→ ReviewerOutput (FindingDraft[]). Correct scope for Phase 1: the slice's goal
is the loop, not the brain. Triage/specialists/judge arrive in Phase 4.
"""

from __future__ import annotations

from dataclasses import dataclass

from ido.llm.client import LLMClient
from ido.llm.prompts import load_prompt
from ido.llm.schema import LLMUsage, ReviewerOutput
from ido.review.context import ReviewContext

PROMPT_NAME = "reviewer"


@dataclass
class AgentResult:
    output: ReviewerOutput
    prompt_version: str
    usage: LLMUsage


def run_reviewer(client: LLMClient, ctx: ReviewContext) -> AgentResult:
    system, version = load_prompt(PROMPT_NAME)
    output, usage = client.structured(
        system=system,
        user=ctx.render_user_payload(),
        schema=ReviewerOutput,
    )
    return AgentResult(output=output, prompt_version=version, usage=usage)

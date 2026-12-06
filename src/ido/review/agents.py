"""ReviewerAgent — the single-pipeline brain (plan 8.2).

One model, one structured call: budgeted diff + PR metadata (untrusted-wrapped)
→ ReviewerOutput (FindingDraft[]).

`IDO_REVIEW_PROMPT` picks the system prompt: "v2" (default, `reviewer.md`) or
"v3" (`reviewer_v3.md`: removed-safeguard policy, calibrated confidence,
anchoring for removals, plus per-language checklists for the languages in the
diff, `ido.llm.policies`).
"""

from __future__ import annotations

from dataclasses import dataclass

from ido.llm.client import LLMClient
from ido.llm.prompts import load_prompt
from ido.llm.schema import LLMUsage, ReviewerOutput
from ido.review.context import ReviewContext

PROMPT_NAME = "reviewer"
PROMPT_NAMES = {"v2": "reviewer", "v3": "reviewer_v3"}


@dataclass
class AgentResult:
    output: ReviewerOutput
    prompt_version: str
    usage: LLMUsage


def reviewer_system(ctx: ReviewContext, prompt: str | None = None) -> tuple[str, str]:
    """(system prompt, version) for the configured reviewer prompt."""
    if prompt is None:
        from ido.core.config import get_settings

        prompt = get_settings().review_prompt
    system, version = load_prompt(PROMPT_NAMES.get(prompt, PROMPT_NAME))
    if prompt == "v3":
        from ido.llm.policies import policy_block

        block = policy_block([f.new_path for f in ctx.included])
        if block:
            system = system + "\n\n" + block
    if ctx.money_focus:
        # money and data-loss guard: checklist for PRs touching money or schema
        from ido.moneyguard.model import money_addendum

        addendum, money_version = money_addendum()
        system = system + "\n\n" + addendum
        version = f"{version}+{money_version}"
    if ctx.teaching_level:
        from ido.teaching.comments import PROMPT_VERSION as TEACH_VERSION
        from ido.teaching.comments import teaching_addendum

        system = system + "\n\n" + teaching_addendum(ctx.teaching_level)
        version = f"{version}+{TEACH_VERSION}"
    return system, version


def run_reviewer(client: LLMClient, ctx: ReviewContext) -> AgentResult:
    system, version = reviewer_system(ctx)
    output, usage = client.structured(
        system=system,
        user=ctx.render_user_payload(),
        schema=ReviewerOutput,
    )
    return AgentResult(output=output, prompt_version=version, usage=usage)

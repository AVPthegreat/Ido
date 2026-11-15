"""TriageAgent: cheap classification + specialist selection (plan 8.3).

Failure policy: triage is an optimization, not a gate. Any failure
(unparseable output, provider error) degrades to "run all specialists" —
never to "skip the review".
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ido.llm.client import LLMClient
from ido.llm.prompts import load_prompt
from ido.llm.schema import SPECIALIST_ROLES, LLMUsage, TriageOutput
from ido.review.context import ReviewContext

logger = logging.getLogger("ido.triage")

PROMPT_NAME = "triage"


@dataclass
class TriageResult:
    output: TriageOutput
    prompt_version: str
    usage: LLMUsage


def run_triage(client: LLMClient, ctx: ReviewContext) -> TriageResult:
    system, version = load_prompt(PROMPT_NAME)
    output, usage = client.structured(
        system=system,
        user=ctx.render_user_payload(with_repo_context=False),
        schema=TriageOutput,
        temperature=0.0,
    )
    return TriageResult(output=output, prompt_version=version, usage=usage)


def selected_specialists(triage: TriageResult, ctx: ReviewContext) -> list[str]:
    """The specialist list to run, validated + degraded-to-default on doubt."""
    chosen = triage.output.run_specialists
    if not chosen and ctx.included:
        # triage said "nothing" on a code diff: don't trust the skip with
        # anything but an explicit docs-only verdict
        if triage.output.pr_type != "docs":
            return sorted(SPECIALIST_ROLES)
        return []
    roles = [r for r in SPECIALIST_ROLES if r in chosen]
    from ido.core.config import get_settings

    if get_settings().multi_policy == "v2" and triage.output.pr_type in ("code", "mixed"):
        # real_v2 tuning: the cheap triage skipped the security specialist on
        # ~43% of code PRs, including removed escapes, limits and permission
        # checks; on code, correctness and security always run
        for must in ("correctness", "security"):
            if must not in roles:
                roles.append(must)
        roles = [r for r in SPECIALIST_ROLES if r in roles]
    return roles

"""JudgeAgent: merge/rank/final severity + summary (plan 8.3, temp 0.0).

The judge advises; code disposes — the comment budget and the allowed
actions are enforced in pipeline code, never delegated to the model.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ido.llm.client import LLMClient
from ido.llm.prompts import load_prompt
from ido.llm.schema import JudgeOutput, LLMUsage
from ido.review.context import ReviewContext
from ido.verify.gate import GatedFinding

logger = logging.getLogger("ido.judge")

PROMPT_NAME = "judge"


@dataclass
class JudgeResult:
    output: JudgeOutput
    prompt_version: str
    usage: LLMUsage


def render_findings_block(findings: list[GatedFinding]) -> str:
    blocks = []
    for g in findings:
        d = g.draft
        verdict, justification = g.verifier.get("verdict", "?"), g.verifier.get("justification", "")
        blocks.append(
            f"- {g.external_key} ({d.file_path}:{d.line_start}) [{d.severity} {d.category}] "
            f"verifier={verdict}\n"
            f"  title: {d.title}\n  claim: {d.description[:300]}\n"
            f"  verifier said: {justification[:200]}"
        )
    return "\n".join(blocks)


def run_judge(client: LLMClient, ctx: ReviewContext, findings: list[GatedFinding]) -> JudgeResult:
    system, version = load_prompt(PROMPT_NAME)
    user = "\n\n".join(
        [
            ctx.render_user_payload(with_repo_context=False),
            "---\nVERIFIED FINDINGS:\n" + render_findings_block(findings),
        ]
    )
    output, usage = client.structured(system=system, user=user, schema=JudgeOutput, temperature=0.0)
    return JudgeResult(output=output, prompt_version=version, usage=usage)

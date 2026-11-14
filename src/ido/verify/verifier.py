"""G2 skeptical verifier: one batched cross-model call (plan Section 9).

Batched, not per-finding: one call carrying all survivors is ~N× cheaper
and the verifier sees the whole diff context once. Missing/invalid verdicts
degrade to UNCERTAIN — and the post policy never posts UNCERTAIN.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from ido.llm.client import LLMClient
from ido.llm.prompts import load_prompt
from ido.llm.schema import LLMUsage, VerifierOutput
from ido.review.context import ReviewContext
from ido.verify.gate import GatedFinding

logger = logging.getLogger("ido.verifier")

PROMPT_NAME = "verifier"


@dataclass
class VerifierResult:
    verdicts: dict[str, tuple[str, str]]  # external_key -> (verdict, justification)
    prompt_version: str
    usage: LLMUsage


def render_findings_block(findings: list[GatedFinding]) -> str:
    blocks = []
    for i, g in enumerate(findings, start=1):
        d = g.draft
        quotes = " | ".join(q[:80] for q in d.evidence[:3]) or "(none)"
        blocks.append(
            f"### {i}. {g.external_key} ({d.file_path}:{d.line_start}-{d.line_end}) "
            f"[{d.severity} {d.category}]\n"
            f"title: {d.title}\n"
            f"claim: {d.description}\n"
            f"evidence: {quotes}"
        )
    return "\n\n".join(blocks)


def run_verifier(
    client: LLMClient,
    ctx: ReviewContext,
    findings: list[GatedFinding],
) -> VerifierResult:
    from ido.core.config import get_settings

    # IDO_MULTI_POLICY=v2: the calibrated verifier (reject only what the code
    # contradicts); v1 is the original skeptical prompt
    name = "verifier_v2" if get_settings().multi_policy == "v2" else PROMPT_NAME
    system, version = load_prompt(name)
    user = "\n\n".join(
        [
            ctx.render_user_payload(),
            "---\nFINDINGS TO VERIFY:\n" + render_findings_block(findings),
        ]
    )
    output, usage = client.structured(
        system=system, user=user, schema=VerifierOutput, temperature=0.0
    )

    verdicts: dict[str, tuple[str, str]] = {}
    by_index = {g_i: g for g_i, g in enumerate(findings, start=1)}
    for item in output.verdicts:
        g = by_index.get(item.index)
        if g is not None:
            verdicts[g.external_key] = (item.verdict, item.justification)
    # anything unverdicted -> UNCERTAIN
    for g in findings:
        verdicts.setdefault(g.external_key, ("UNCERTAIN", "no verdict returned"))
    return VerifierResult(verdicts=verdicts, prompt_version=version, usage=usage)

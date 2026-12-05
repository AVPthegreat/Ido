"""SpecialistAgents: parallel focused reviewers (plan 8.3).

In-process parallelism over threads: the LLM calls are I/O-bound and the
worker stack is sync (RQ + sync SQLAlchemy), so a ThreadPoolExecutor is the
honest fit — the plan's asyncio shape maps 1:1 if/when the pipeline goes
async. G0 dedupe downstream is order-sensitive, so results are re-sorted
into canonical role priority after gathering.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import TYPE_CHECKING

from ido.llm.budget import BudgetExceeded
from ido.llm.client import LLMClient, LLMError
from ido.llm.prompts import load_prompt
from ido.llm.schema import ReviewerOutput
from ido.moneyguard.model import MONEY_FOCUS
from ido.review.agents import AgentResult
from ido.review.context import ReviewContext

if TYPE_CHECKING:
    from ido.llm.router import ModelRouter

PROMPT_NAME = "specialist"

ROLES: dict[str, str] = {
    "correctness": (
        "Logic errors: wrong operators, off-by-one, inverted conditions, dead "
        "branches, unhandled error paths, broken contracts with callers, "
        "misuse of APIs, None/undefined dereferences, wrong argument order."
    ),
    "security": (
        "Injection (SQL/command/path), hardcoded secrets, missing authz checks, "
        "unsafe deserialization, traversal, SSRF-reachable fetches, crypto misuse."
    ),
    "concurrency": (
        "Races, check-then-act windows, missing locks, shared mutable state, "
        "thread/async safety of caches and singletons, deadlocks."
    ),
    "performance": (
        "N+1 queries, work inside loops that hoists out, accidental O(n^2), "
        "unbounded result sets, repeated allocation on hot paths."
    ),
    "tests": (
        "Changed behavior with no corresponding test change, where the "
        "untested path is risky (money, auth, parsing, migrations). Only "
        "report when the gap is concrete and important."
    ),
    "style": (
        "Only style that HIDES a bug: shadowed variables, misleading names on "
        "security-relevant code, dead code that looks live. Pure formatting "
        "belongs to linters — never report it."
    ),
    # money and data-loss guard (ido.moneyguard): only added to a review when
    # IDO_MONEYGUARD_ENABLED is on and the PR touches money or schema code;
    # never chosen by triage (not in SPECIALIST_ROLES)
    "money": MONEY_FOCUS,
}

# canonical order for G0 dedupe determinism (higher priority first)
ROLE_PRIORITY = [
    "security",
    "money",
    "correctness",
    "concurrency",
    "performance",
    "tests",
    "style",
]


def _render_system(role: str) -> tuple[str, str]:
    base, version = load_prompt(PROMPT_NAME)
    focus = ROLES.get(role, "")
    return base.replace("{ROLE}", role).replace("{FOCUS}", focus), version


def specialist_system(role: str, ctx: ReviewContext) -> tuple[str, str]:
    """System prompt for a specialist. IDO_MULTI_POLICY=v2 appends the v3
    addendum (removed safeguards, calibrated confidence, anchoring) and the
    language checklists for the diff (ido.llm.policies); the base text stays
    first, so the prompt still starts with `_render_system(role)`."""
    from ido.core.config import get_settings

    system, version = _render_system(role)
    parts = [system]
    if get_settings().multi_policy == "v2":
        from ido.llm.policies import policy_block

        addendum, add_version = load_prompt("specialist_addendum_v3")
        parts.append(addendum)
        version = f"{version}+{add_version}"
        block = policy_block([f.new_path for f in ctx.included])
        if block:
            parts.append(block)
    if ctx.teaching_level:
        from ido.teaching.comments import PROMPT_VERSION as TEACH_VERSION
        from ido.teaching.comments import teaching_addendum

        parts.append(teaching_addendum(ctx.teaching_level))
        version = f"{version}+{TEACH_VERSION}"
    return "\n\n".join(parts), version


def run_specialist(client: LLMClient, role: str, ctx: ReviewContext) -> AgentResult:
    system, version = specialist_system(role, ctx)
    output, usage = client.structured(
        system=system, user=ctx.render_user_payload(), schema=ReviewerOutput
    )
    return AgentResult(output=output, prompt_version=version, usage=usage)


def run_specialists(
    client: LLMClient, ctx: ReviewContext, roles: list[str]
) -> dict[str, AgentResult]:
    """Run the selected specialists in parallel; deterministic order out."""
    if not roles:
        return {}
    with ThreadPoolExecutor(max_workers=min(4, len(roles))) as pool:
        futures = {role: pool.submit(run_specialist, client, role, ctx) for role in roles}
        results = {role: fut.result() for role, fut in futures.items()}
    return {role: results[role] for role in ROLE_PRIORITY if role in results}


def run_specialists_routed(
    router: ModelRouter, ctx: ReviewContext, roles: list[str]
) -> tuple[dict[str, AgentResult], dict[str, BudgetExceeded | LLMError]]:
    """TR-005: each specialist on its agent's model (security / logic / quality).

    A specialist refused by the budget, or whose model is unavailable after
    retries (spec TEST-010, "partial review still posted"), is skipped
    (returned in the second dict) while the others' results are kept;
    nothing else is swallowed.
    """
    if not roles:
        return {}, {}

    def one(role: str) -> AgentResult | BudgetExceeded | LLMError:
        try:
            return run_specialist(router.for_specialist(role), role, ctx)
        except (BudgetExceeded, LLMError) as exc:
            return exc

    with ThreadPoolExecutor(max_workers=min(4, len(roles))) as pool:
        futures = {role: pool.submit(one, role) for role in roles}
        outcomes = {role: fut.result() for role, fut in futures.items()}
    results: dict[str, AgentResult] = {}
    stops: dict[str, BudgetExceeded | LLMError] = {}
    for role in ROLE_PRIORITY:
        if role not in outcomes:
            continue
        out = outcomes[role]
        if isinstance(out, (BudgetExceeded, LLMError)):
            stops[role] = out
        else:
            results[role] = out
    return results, stops

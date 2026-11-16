"""Chunked multi-agent review of a PR over the single-pass limit.

The multi pipeline (review/multi.py) calls into this module only when a PR
is over `IDO_FULL_REVIEW_MAX_LINES` / `IDO_FULL_REVIEW_MAX_FILES` and chunked
review is on. Everything before the agents (fetch, incremental plan, static
analysis) and everything after them (G0, fusion, filters, learnings, repeat
suppression, storing, ONE posted review) stays the pipeline's own code.
This module owns the parts in between:

1. `prepare_runs`: one ReviewContext per chunk (review/chunking.py plans the
   chunks), each with a short PR overview (title, every changed file, a
   one-line summary of the other chunks) so cross-file issues stay visible.
2. `run_chunk_agents`: triage + specialists per chunk, at most
   `IDO_CHUNK_PARALLELISM` chunks at once, admitted strictly in risk order
   and only while the budget still covers the chunk plus what is reserved
   for the verifier and judge (`ChunkBudget`). A chunk that does not fit is
   not started, and neither is any chunk after it.
3. `dedupe_across_chunks`: one comment per root cause across chunks.
4. `run_chunk_verifiers`: the G2 verifier per chunk (each sees its own diff),
   merged into one result.
5. `judge_context` and `coverage_note`: the judge's view and the summary
   block saying what the AI reviewed, what was static-only and why.

Agent calls run in worker threads; nothing here touches the DB session
(the pipeline flushes spend and writes audit rows on its own thread).
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from types import SimpleNamespace

from ido.core.config import Settings
from ido.llm.budget import BudgetExceeded, BudgetGuard
from ido.llm.client import LLMError
from ido.llm.pricing import cost_usd, estimate_tokens
from ido.llm.prompts import load_prompt
from ido.llm.router import ModelRouter
from ido.llm.schema import SPECIALIST_ROLES, LLMUsage, ReviewerOutput, TriageOutput
from ido.review.agents import AgentResult
from ido.review.chunking import Chunk, ChunkPlan
from ido.review.context import ReviewContext
from ido.review.diffmodel import FileDiff
from ido.review.triage import TriageResult
from ido.verify.gate import CheckRecord, GatedFinding, _claims_similar

logger = logging.getLogger("ido.chunked")

OVERVIEW_MAX_PATHS = 150
OVERVIEW_MAX_CHARS = 6000
ALSO_AT_MAX = 5
# a verifier call carries the chunk payload plus the findings block
VERIFIER_FINDINGS_TOKENS = 1500

_FUNC_RE = re.compile(r"^@@[^@]*@@\s*(.+)$")


@dataclass
class ChunkRun:
    chunk: Chunk
    ctx: ReviewContext
    # pending | reviewed | partial | budget | time | llm_down | not_run
    status: str = "pending"
    reason: str = ""
    triage: TriageResult | None = None
    roles: list[str] = field(default_factory=list)
    results: dict[str, AgentResult] = field(default_factory=dict)
    stops: dict[str, BudgetExceeded | LLMError] = field(default_factory=dict)
    # planning estimates (USD, tokens): agents = triage + specialists
    agents_usd: float = 0.0
    agents_tokens: int = 0
    verifier_usd: float = 0.0
    verifier_tokens: int = 0
    margin_usd: float = 0.0  # one worst-case call: what the guard checks at the edge

    @property
    def index(self) -> int:
        return self.chunk.index

    @property
    def ran(self) -> bool:
        return self.status in ("reviewed", "partial")

    def drafts(self) -> list:
        out = []
        for agent in self.results.values():
            out.extend(agent.output.findings)
        return out


# --- context -----------------------------------------------------------------------


def _functions(files: list[FileDiff], limit: int = 6) -> list[str]:
    """Function/class names from the hunk headers (git's funcname context)."""
    seen: list[str] = []
    for f in files:
        for h in f.hunks:
            m = _FUNC_RE.match(h.header)
            if not m:
                continue
            name = m.group(1).strip()[:60]
            if name and name not in seen:
                seen.append(name)
            if len(seen) >= limit:
                return seen
    return seen


def chunk_line(c: Chunk) -> str:
    paths = c.paths
    shown = ", ".join(paths[:4]) + (f" (+{len(paths) - 4} more)" if len(paths) > 4 else "")
    tags = ["security-sensitive"] if c.security else []
    funcs = _functions(c.files)
    touches = f"; touches: {'; '.join(funcs)}" if funcs else ""
    tag = f"{', '.join(tags)}, " if tags else ""
    return f"Part {c.index} ({tag}{c.lines} lines): {shown}{touches}"


def pr_overview(plan: ChunkPlan, current: int | None, title: str) -> str:
    """The whole-PR picture each chunk's agents get (PR-derived: untrusted)."""
    n = len(plan.chunks)
    lines = [
        f"Pull request: {title[:200]}",
        f"{plan.total_files} changed file(s); {plan.reviewable_files} reviewable, "
        f"{plan.reviewable_lines} changed line(s). Reviewed in {n} part(s)"
        + (f"; this is part {current}." if current else "."),
        "Parts:",
    ]
    lines += [f"- {chunk_line(c)}" for c in plan.chunks if c.index != current]
    if plan.deferred:
        lines.append(f"Static analysis only (over the review limits): {len(plan.deferred)} file(s)")
    lines.append("All changed files:")
    chunk_of = plan.chunk_of()
    every = (
        [p for c in plan.chunks for p in c.paths]
        + [p for p, _ in plan.deferred]
        + [p for p, _ in plan.skipped]
    )
    for path in every[:OVERVIEW_MAX_PATHS]:
        where = f"part {chunk_of[path]}" if path in chunk_of else "not in AI review"
        lines.append(f"- {path} ({where})")
    if len(every) > OVERVIEW_MAX_PATHS:
        lines.append(f"- and {len(every) - OVERVIEW_MAX_PATHS} more")
    text = "\n".join(lines)
    return text[:OVERVIEW_MAX_CHARS]


def chunk_note(index: int, total: int) -> str:
    return (
        f"This is part {index} of {total} of a large pull request reviewed in parts. The diff "
        "block holds only this part's files; the pr_overview block lists the rest of the PR. "
        "Report findings only on lines of this part's diff. Use the overview to reason about "
        "effects across files (callers, contracts, shared state) and name the other file in "
        "the description when a finding depends on it."
    )


def _static_block(report, paths: set[str]) -> str:  # noqa: ANN001 - StaticReport
    from ido.review.context import wrap_untrusted
    from ido.static_analysis.fusion import context_block

    if report is None:
        return ""
    items = [f for f in getattr(report, "reportable", []) if f.file_path in paths]
    block = context_block(SimpleNamespace(reportable=items))  # type: ignore[arg-type]
    return wrap_untrusted("static_analysis", block) if block else ""


def prepare_runs(
    plan: ChunkPlan,
    *,
    base: ReviewContext,
    static_report,  # noqa: ANN001 - StaticReport | None
    attach_surrounding: Callable[[ReviewContext], int] | None = None,
    overview_scans: list | None = None,
) -> list[ChunkRun]:
    """One ReviewContext per chunk, sharing the PR's title, description, scope
    note and teaching level. The overview (file paths and hunk-header names
    come from the PR author) goes through the same injection scan as the PR
    text; `overview_scans` collects the scans that found something."""
    from ido.security.injection import scan as scan_injection

    runs: list[ChunkRun] = []
    for c in plan.chunks:
        overview = scan_injection(pr_overview(plan, c.index, base.title))
        if overview.detected and overview_scans is not None:
            overview_scans.append(overview)
        ctx = ReviewContext(
            repo_full_name=base.repo_full_name,
            pr_number=base.pr_number,
            title=base.title,
            description=base.description,
            head_sha=base.head_sha,
            included=list(c.files),
            scope_note=base.scope_note,
            teaching_level=base.teaching_level,
            pr_overview=overview.neutralized,
            chunk_note=chunk_note(c.index, len(plan.chunks)),
        )
        ctx.static_context = _static_block(static_report, set(c.paths))
        if attach_surrounding is not None:
            attach_surrounding(ctx)
        runs.append(ChunkRun(chunk=c, ctx=ctx))
    return runs


# --- budget ------------------------------------------------------------------------


def _model(router: ModelRouter, role: str, specialist: bool = False) -> str:
    client = router.for_specialist(role) if specialist else router.for_role(role)
    return str(getattr(client, "model", "unknown"))


def estimate_run(
    run: ChunkRun,
    router: ModelRouter,
    settings: Settings,
    roles: list[str],
    *,
    with_triage: bool = True,
) -> None:
    """Fill the run's planning estimates. Expected output tokens per call
    (`IDO_CHUNK_EXPECTED_OUTPUT_TOKENS`); the margin is one call at the full
    output cap, which is what the guard projects for the next call."""
    from ido.review.specialists import specialist_system

    out = max(1, min(settings.chunk_expected_output_tokens, settings.llm_max_output_tokens))
    worst_out = settings.llm_max_output_tokens
    payload = run.ctx.render_user_payload()
    usd = 0.0
    tokens = 0
    margin = 0.0
    if with_triage:
        system, _ = load_prompt("triage")
        t_in = estimate_tokens(system + payload)
        usd += cost_usd(_model(router, "triage"), t_in, out)
        tokens += t_in + out
    for role in roles:
        system, _ = specialist_system(role, run.ctx)
        s_in = estimate_tokens(system + payload)
        model = _model(router, role, specialist=True)
        usd += cost_usd(model, s_in, out)
        tokens += s_in + out
        margin = max(margin, cost_usd(model, s_in, worst_out))
    v_system, _ = load_prompt("verifier_v2" if settings.multi_policy == "v2" else "verifier")
    v_in = estimate_tokens(v_system + payload) + VERIFIER_FINDINGS_TOKENS
    v_model = _model(router, "verifier")
    run.agents_usd, run.agents_tokens = usd, tokens
    run.verifier_usd = cost_usd(v_model, v_in, out)
    run.verifier_tokens = v_in + out
    run.margin_usd = max(margin, cost_usd(v_model, v_in, worst_out))


def candidate_roles(cfg) -> list[str]:  # noqa: ANN001 - RepoConfig
    """Before triage: every specialist the repository allows (worst case)."""
    return [r for r in SPECIALIST_ROLES if cfg.category_allowed(r)]


def _clock() -> float:
    """Monotonic seconds (a function, so tests can move time)."""
    return time.monotonic()


@dataclass
class ChunkBudget:
    """What a chunked review may still spend and how long it may still run.

    Money: the guard's live headroom (per run, which includes the chunked
    cap set with `BudgetGuard.tighten_run_cap`, day, month, installation-day,
    tokens; calls in flight held at their worst case) is read at every
    admission, so spend by other jobs and earlier attempts counts too. A part
    is admitted only when its planned agent cost, the verifier reserved for
    every admitted part, the judge reserve and one worst-case call all fit.

    Time: `deadline` (monotonic seconds) is the pipeline's own deadline, set
    well inside the RQ job timeout. A part is admitted only when
    `part_seconds` for the part plus `tail_seconds` for the verifier, judge
    and posting still fit before it."""

    guard: BudgetGuard | None
    judge_usd: float = 0.0
    judge_tokens: int = 0
    deadline: float | None = None
    part_seconds: float = 0.0
    tail_seconds: float = 0.0

    def time_left(self) -> float:
        return float("inf") if self.deadline is None else self.deadline - _clock()

    def admit(self, run: ChunkRun, inflight: list[ChunkRun], done: list[ChunkRun]) -> str:
        """ "" = start the part; "time" or "budget" = why not."""
        if self.time_left() < self.part_seconds + self.tail_seconds:
            return "time"
        if self.guard is None:
            return ""
        usd, tokens = self.guard.headroom()
        need_usd = (
            run.agents_usd
            + run.verifier_usd
            + sum(r.agents_usd + r.verifier_usd for r in inflight)
            + sum(r.verifier_usd for r in done if r.ran)
            + self.judge_usd
            + run.margin_usd
        )
        need_tokens = (
            run.agents_tokens
            + run.verifier_tokens
            + sum(r.agents_tokens + r.verifier_tokens for r in inflight)
            + sum(r.verifier_tokens for r in done if r.ran)
            + self.judge_tokens
        )
        return "" if need_usd <= usd and need_tokens <= tokens else "budget"


# --- agents ------------------------------------------------------------------------


def _run_one(
    run: ChunkRun,
    router: ModelRouter,
    cfg,  # noqa: ANN001 - RepoConfig
    settings: Settings,
) -> None:
    """Triage + specialists for one chunk (worker thread; never raises for a
    budget stop or an LLM outage: the run's status says what happened)."""
    from ido.review.specialists import run_specialists_routed
    from ido.review.triage import run_triage, selected_specialists

    try:
        run.triage = run_triage(router.for_role("triage"), run.ctx)
        roles = selected_specialists(run.triage, run.ctx)
        run.roles = [r for r in roles if cfg.category_allowed(r)]
    except (BudgetExceeded, LLMError) as exc:
        run.stops["triage"] = exc
        run.status = "budget" if isinstance(exc, BudgetExceeded) else "llm_down"
        run.reason = "triage"
        return
    # the real roles are known now: shrink this chunk's reservation
    estimate_run(run, router, settings, run.roles, with_triage=False)
    results, stops = run_specialists_routed(router, run.ctx, run.roles)
    run.results, run.stops = results, dict(stops)
    if not stops:
        run.status = "reviewed"
    elif results:
        run.status = "partial"
        run.reason = ", ".join(stops)
    else:
        run.status = (
            "budget" if any(isinstance(e, BudgetExceeded) for e in stops.values()) else "llm_down"
        )
        run.reason = ", ".join(stops)


def run_chunk_agents(
    runs: list[ChunkRun],
    *,
    router: ModelRouter,
    cfg,  # noqa: ANN001 - RepoConfig
    settings: Settings,
    budget: ChunkBudget,
    parallelism: int,
    on_part_done: Callable[[ChunkRun], object] | None = None,
) -> None:
    """Triage + specialists for every chunk that fits, in priority order.

    Chunk k+1 never starts unless chunk k has started: when the next chunk
    does not fit, the scheduler waits for running chunks to settle their real
    spend and checks again; with nothing running it stops, and that chunk and
    every later one keep static analysis only. A budget stop or an outage
    inside a chunk also stops new admissions."""
    if any(r.status != "pending" for r in runs):
        return  # already decided (e.g. a shared cap was spent before the first part)
    roles = candidate_roles(cfg)
    for run in runs:
        estimate_run(run, router, settings, roles)
    parallelism = max(1, parallelism)
    inflight: dict[Future, ChunkRun] = {}
    done: list[ChunkRun] = []
    halt = ""
    i = 0
    with ThreadPoolExecutor(max_workers=parallelism) as pool:
        while True:
            while not halt and i < len(runs) and len(inflight) < parallelism:
                run = runs[i]
                why = budget.admit(run, list(inflight.values()), done)
                if why == "time":
                    halt = "time"  # waiting only makes it later
                    run.reason = "time budget"
                    break
                if why:
                    if not inflight:
                        halt = "budget"
                        run.reason = "planned cost over the remaining budget"
                    break
                inflight[pool.submit(_run_one, run, router, cfg, settings)] = run
                i += 1
            if not inflight:
                break
            finished, _ = wait(list(inflight), return_when=FIRST_COMPLETED)
            for fut in finished:
                run = inflight.pop(fut)
                try:
                    fut.result()
                except Exception:  # noqa: BLE001 - one chunk's bug must not lose the others
                    logger.exception("chunk %s failed", run.index)
                    run.status, run.reason = "not_run", "internal error"
                done.append(run)
                if on_part_done is not None:
                    on_part_done(run)
                if run.status in ("budget", "llm_down") or (
                    run.status == "partial"
                    and any(isinstance(e, BudgetExceeded) for e in run.stops.values())
                ):
                    halt = halt or ("llm_down" if run.status == "llm_down" else "budget")
    for run in runs:
        if run.status == "pending":
            run.status = halt if halt in ("budget", "time") else "not_run"
            if halt == "llm_down":
                run.reason = "language model unavailable"
            elif halt == "time":
                run.reason = "time budget"


def aggregate(
    runs: list[ChunkRun],
) -> tuple[TriageResult, dict[str, AgentResult]]:
    """One triage result and one result per role across all chunks, so the
    pipeline's attribution, usage and injection-flag code works unchanged."""
    from ido.review.specialists import ROLE_PRIORITY

    triage_usage = LLMUsage(model="none (chunked)")
    flags = False
    risk_areas: list[str] = []
    version = "n/a"
    for run in runs:
        if run.triage is not None:
            triage_usage = triage_usage + run.triage.usage
            flags = flags or run.triage.output.injection_flag
            risk_areas += [a for a in run.triage.output.risk_areas if a not in risk_areas]
            version = run.triage.prompt_version
    triage_usage.model = next(
        (r.triage.usage.model for r in runs if r.triage is not None), triage_usage.model
    )
    triage = TriageResult(
        output=TriageOutput.model_construct(
            pr_type="mixed",
            risk_areas=risk_areas[:10],
            run_specialists=sorted({role for r in runs for role in r.roles}),
            injection_flag=flags,
        ),
        prompt_version=version,
        usage=triage_usage,
    )
    merged: dict[str, AgentResult] = {}
    for role in ROLE_PRIORITY:
        parts = [r.results[role] for r in runs if role in r.results]
        if not parts:
            continue
        usage = parts[0].usage
        for p in parts[1:]:
            usage = usage + p.usage
        usage.model = parts[0].usage.model
        merged[role] = AgentResult(
            # model_construct: the per-call 32-finding cap applies per chunk, not to the sum
            output=ReviewerOutput.model_construct(
                findings=[d for p in parts for d in p.output.findings],
                injection_flag=any(p.output.injection_flag for p in parts),
                summary="",
            ),
            prompt_version=parts[0].prompt_version,
            usage=usage,
        )
    return triage, merged


# --- merging -----------------------------------------------------------------------


def dedupe_across_chunks(
    passed: list[GatedFinding],
    chunk_of_draft: dict[int, int],
    *,
    still_open: list[GatedFinding] | None = None,
) -> int:
    """One comment per root cause across chunks: findings of different chunks
    with the same category and a similar title fold into the strongest one
    (G0 order: severity, then confidence), which then names the other places.
    G0 already removed same-file duplicates. Call it on the findings that
    passed the verifier, so a rejected representative never takes the other
    parts' copies with it. `still_open`: findings not re-posted because the
    same comment is still open from an earlier commit; a copy of one of them
    from another place is folded into it too (its earlier comment already
    named that place). Returns how many were folded."""
    open_keys = {id(g) for g in still_open or []}
    keepers: list[GatedFinding] = list(still_open or [])
    also: dict[str, list[str]] = {}
    folded = 0
    for g in passed:
        mine = chunk_of_draft.get(id(g.draft))
        hit = next(
            (
                k
                for k in keepers
                if (id(k) in open_keys or chunk_of_draft.get(id(k.draft)) != mine)
                and k.draft.category == g.draft.category
                and _claims_similar(k.draft.title, g.draft.title)
            ),
            None,
        )
        if hit is None:
            keepers.append(g)
            continue
        g.gate_status = "rejected"
        g.rejection_reason = f"same root cause as {hit.external_key} (another chunk)"
        g.checks.append(
            CheckRecord(
                "cross_chunk_duplicate",
                _fail(),
                {"duplicate_of": hit.external_key, "chunk": mine},
            )
        )
        also.setdefault(hit.external_key, []).append(f"{g.draft.file_path}:{g.draft.line_start}")
        folded += 1
    for k in keepers:
        if id(k) in open_keys:
            continue  # not posted again: its comment stays as it is
        places = also.get(k.external_key)
        if not places:
            continue
        shown = ", ".join(f"`{p}`" for p in places[:ALSO_AT_MAX])
        more = f" and {len(places) - ALSO_AT_MAX} more" if len(places) > ALSO_AT_MAX else ""
        # in place: the pipeline maps drafts to their agent and chunk by identity
        k.draft.description = (
            f"{k.draft.description}\n\nThe same issue also appears at {shown}{more}."
        )
    return folded


def _fail():  # noqa: ANN202
    from ido.db.models import CheckResult

    return CheckResult.fail


class TimeBudget(Exception):
    """A stage was not started: the pipeline's deadline had passed."""


def run_chunk_verifiers(
    router: ModelRouter,
    runs: list[ChunkRun],
    survivors: list[GatedFinding],
    chunk_of_draft: dict[int, int],
    *,
    parallelism: int,
    time_left: Callable[[], float] | None = None,
):  # noqa: ANN201 - (VerifierResult | None, dict[int, exception])
    """The G2 verifier per chunk (each with its own diff), merged. A finding
    whose chunk's verifier could not run (budget, outage, or the deadline had
    passed when it would start) gets UNCERTAIN, so it is not posted."""
    from ido.verify.verifier import VerifierResult, run_verifier

    by_index = {r.index: r for r in runs}
    groups: dict[int, list[GatedFinding]] = {}
    for g in survivors:
        idx = chunk_of_draft.get(id(g.draft))
        if idx in by_index:
            groups.setdefault(idx, []).append(g)
    if not groups:
        return None, {}

    def one(idx: int):  # noqa: ANN202
        if time_left is not None and time_left() < 0:
            return TimeBudget("deadline passed before the verifier")
        try:
            return run_verifier(router.for_role("verifier"), by_index[idx].ctx, groups[idx])
        except (BudgetExceeded, LLMError) as exc:
            return exc

    with ThreadPoolExecutor(max_workers=max(1, min(parallelism, len(groups)))) as pool:
        futures = {idx: pool.submit(one, idx) for idx in sorted(groups)}
        outcomes = {idx: fut.result() for idx, fut in futures.items()}
    verdicts: dict[str, tuple[str, str]] = {}
    usage: LLMUsage | None = None
    version = "n/a"
    stops: dict[int, BudgetExceeded | LLMError | TimeBudget] = {}
    for idx, out in outcomes.items():
        if isinstance(out, (BudgetExceeded, LLMError, TimeBudget)):
            stops[idx] = out
            continue
        verdicts.update(out.verdicts)
        usage = out.usage if usage is None else usage + out.usage
        version = out.prompt_version
    if usage is None:
        return None, stops
    for idx in stops:
        for g in groups[idx]:
            verdicts[g.external_key] = (
                "UNCERTAIN",
                "verifier did not run for this part (budget, LLM outage or time budget): "
                "not posted",
            )
    return VerifierResult(verdicts=verdicts, prompt_version=version, usage=usage), stops


def judge_context(
    runs: list[ChunkRun],
    plan: ChunkPlan,
    base: ReviewContext,
    keepers: list[GatedFinding],
    *,
    max_lines: int,
) -> ReviewContext:
    """The judge's view: the PR overview and the diff of the files that have
    findings (in the judge's ranking order, up to `max_lines`)."""
    from ido.security.injection import scan as scan_injection

    view = {f.new_path: f for r in runs for f in r.ctx.included}
    included: list[FileDiff] = []
    lines = 0
    for g in keepers:
        f = view.get(g.draft.file_path)
        if f is None or f in included:
            continue
        n = f.additions + f.deletions
        if lines + n > max_lines and included:
            continue
        included.append(f)
        lines += n
    return ReviewContext(
        repo_full_name=base.repo_full_name,
        pr_number=base.pr_number,
        title=base.title,
        description=base.description,
        head_sha=base.head_sha,
        included=included,
        scope_note=base.scope_note,
        teaching_level=base.teaching_level,
        pr_overview=scan_injection(pr_overview(plan, None, base.title)).neutralized,
        chunk_note=(
            "This large pull request was reviewed in parts; the diff block holds only the "
            "files that have findings, and the pr_overview block lists every part."
        ),
    )


def judge_estimate(router: ModelRouter, settings: Settings, plan: ChunkPlan) -> tuple[float, int]:
    """Reserve for the one judge call (findings + up to one chunk of diff)."""
    out = max(1, min(settings.chunk_expected_output_tokens, settings.llm_max_output_tokens))
    system, _ = load_prompt("judge")
    t_in = (
        estimate_tokens(system)
        + settings.chunk_lines * 12 // 4  # ~12 chars a diff line
        + OVERVIEW_MAX_CHARS // 4
        + VERIFIER_FINDINGS_TOKENS
    )
    return cost_usd(_model(router, "judge"), t_in, out), t_in + out


# --- the summary -------------------------------------------------------------------

_STATUS_WORDS = {
    "budget": "the review budget was reached",
    "time": "stopped: time budget (the review must finish inside the job timeout)",
    "llm_down": "the language model was unavailable",
    "not_run": "it could not be reviewed",
}


def _paths(items: list[str], limit: int = 6) -> str:
    shown = ", ".join(f"`{p}`" for p in items[:limit])
    return shown + (f" and {len(items) - limit} more" if len(items) > limit else "")


def coverage_note(
    plan: ChunkPlan,
    runs: list[ChunkRun],
    *,
    lines: int,
    files: int,
    max_lines: int,
    max_files: int,
) -> str:
    """The summary block: what the AI reviewed, what got static analysis only
    or was skipped, and why. (Sanitized by the poster with the rest.)"""
    reviewed = [r for r in runs if r.ran]
    out = [
        f"**Large PR, reviewed in parts.** This PR changes {lines} line(s) in {files} "
        f"reviewable file(s), over the single-pass limit ({max_lines} lines or {max_files} "
        "files), so Ido split it into risk-ranked parts (security-sensitive and source code "
        "first) and ran the multi-agent review on each part. Findings below are merged "
        "across parts.",
        "",
    ]
    if reviewed:
        n_files = sum(len(r.chunk.files) for r in reviewed)
        n_lines = sum(r.chunk.lines for r in reviewed)
        out.append(
            f"- **AI-reviewed:** {len(reviewed)} of {len(runs)} part(s), {n_files} file(s), "
            f"{n_lines} changed line(s)."
        )
        for r in reviewed:
            extra = ""
            if r.status == "partial":
                extra = f" (partly: the {r.reason} specialist(s) could not run)"
            out.append(f"  - Part {r.index}: {_paths(r.chunk.paths, 4)}{extra}")
    else:
        out.append("- **AI-reviewed:** none of the parts.")
    partial = [p for r in reviewed for p in r.chunk.partial]
    if partial:
        shown = ", ".join(f"`{p}` (first {s} of {t} lines)" for p, s, t in partial[:4])
        out.append(f"- **Partly read (file larger than a part):** {shown}.")
    missed = [r for r in runs if not r.ran]
    if missed:
        for status in ("budget", "time", "llm_down", "not_run"):
            group = [r for r in missed if r.status == status]
            if not group:
                continue
            paths = [p for r in group for p in r.chunk.paths]
            parts = ", ".join(str(r.index) for r in group)
            out.append(
                f"- **Static analysis only, {_STATUS_WORDS[status]}:** part(s) {parts} "
                f"({len(paths)} file(s)): {_paths(paths)}."
            )
    if plan.deferred:
        paths = [p for p, _ in plan.deferred]
        out.append(
            f"- **Static analysis only, over the chunked-review limits** (lowest risk first): "
            f"{len(paths)} file(s): {_paths(paths)}."
        )
    if plan.skipped:
        reasons = sorted({why for _, why in plan.skipped})
        out.append(
            f"- **Not for AI review** ({', '.join(reasons)}): {len(plan.skipped)} file(s): "
            f"{_paths([p for p, _ in plan.skipped])}."
        )
    return "\n".join(out)


def fully_covered(plan: ChunkPlan, runs: list[ChunkRun]) -> bool:
    """True when the AI read every reviewable file in full (the next push may
    then be reviewed incrementally against this commit)."""
    return (
        not plan.deferred
        and all(r.status == "reviewed" for r in runs)
        and not any(r.chunk.partial for r in runs)
    )


def stop_note(runs: list[ChunkRun]) -> str:
    """The degraded note when some parts got no (or partial) AI review; starts
    with "Partial" so the review is stored as degraded="partial"."""
    missed = [r for r in runs if r.status in ("budget", "time", "llm_down", "not_run")]
    partial = [r for r in runs if r.status == "partial"]
    if not missed and not partial:
        return ""
    if any(r.status == "budget" for r in missed) or any(
        isinstance(e, BudgetExceeded) for r in partial for e in r.stops.values()
    ):
        why = "the review budget was reached"
    elif any(r.status == "time" for r in missed):
        why = "the time budget was reached (stopped: time budget)"
    elif any(r.status == "llm_down" for r in missed) or partial:
        why = "the language model was unavailable"
    else:
        why = "a part could not be reviewed"
    done = len([r for r in runs if r.ran])
    if not done:
        return (
            f"AI review did not run: {why} before the first of {len(runs)} part(s). This review "
            "is degraded to static analysis only."
        )
    return (
        f"Partial AI review: {why} after {done} of {len(runs)} part(s). The parts not "
        "reviewed by AI got static analysis only; they are listed below."
    )

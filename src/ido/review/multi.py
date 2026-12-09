"""Phase 4 multi-agent pipeline: triage -> specialists -> G0 -> G2 -> judge.

Owned by review/multi.py so the single-pipeline path (still the default)
stays untouched until the eval harness proves non-regression. Shared
helpers (_apply_reanchor, gate, poster) come from the single implementation.

Post policy after G2 (plan Section 9):
  CONFIRMED -> post (normal wording)
  PLAUSIBLE -> post with softer wording, counts against budget
  REJECTED  -> store rejected (verifier justification attached)
  UNCERTAIN -> store, do not post
The judge ranks and sets final severity; code enforces the comment budget —
the model advises, code disposes.
"""

from __future__ import annotations

import time

from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import get_settings
from ido.db.models import (
    CheckResult,
    Finding,
    GateCheck,
    JobStatus,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
    ReviewStatus,
)
from ido.github.client import GitHubClient, GitHubError
from ido.github.fake import FakeGitHubClient
from ido.llm.budget import BudgetExceeded, BudgetGuard
from ido.llm.client import LLMClient, LLMError
from ido.llm.router import ModelRouter
from ido.llm.schema import LLMUsage, TriageOutput
from ido.mcp.enrich import maybe_enrich
from ido.repo_config import RepoConfig
from ido.review.check_run import publish_check_run
from ido.review.context import build_context
from ido.review.diffmodel import parse_files
from ido.review.pipeline import (
    ACTOR,
    InlineComment,
    PipelineResult,
    _apply_reanchor,
    _kill_switch_skip,
)
from ido.review.post_claim import claim_post, settle_failed_post
from ido.review.poster import (
    Receipt,
    format_inline_comment,
    format_summary,
    inline_comment_ids,
    post_review,
    receipt_model,
)
from ido.security.injection import scan as scan_injection
from ido.static_analysis.fusion import (
    candidate_drafts,
    fuse,
    guard_provenance,
    unverified_candidates,
)
from ido.static_analysis.models import StaticFinding
from ido.static_analysis.stage import persist_static, run_static_stage
from ido.verify.gate import CheckRecord, GatedFinding, run_gate
from ido.verify.repeats import Repeat, apply_repeat_suppression, still_open_lines
from ido.verify.staleness import reanchor

_VERDICT_CHECK = {
    "CONFIRMED": CheckResult.pass_,
    "PLAUSIBLE": CheckResult.warn,
    "UNCERTAIN": CheckResult.warn,
    "REJECTED": CheckResult.fail,
}


def run_multi_pipeline(
    session: Session,
    *,
    job: ReviewJob,
    pull_request: PullRequest,
    repository: Repository,
    llm: LLMClient,
    github: GitHubClient | FakeGitHubClient,
    post: bool,
    repo_config: RepoConfig | None,
    router: ModelRouter | None = None,
    budget: BudgetGuard | None = None,
) -> PipelineResult:
    from ido.review.degrade import (
        contract_loss_note,
        llm_skip_reason,
        record_stop,
        stop_note,
        usage_with_budget,
    )
    from ido.review.judge import run_judge
    from ido.review.specialists import run_specialists_routed
    from ido.review.triage import TriageResult, run_triage, selected_specialists
    from ido.verify.verifier import run_verifier

    started = time.monotonic()
    settings = get_settings()
    cfg = repo_config or RepoConfig()
    result = PipelineResult()
    repo_full_name = repository.full_name

    if not cfg.enabled:
        return _kill_switch_skip(session, job, pull_request, repository)

    if router is None:
        router = ModelRouter.single(llm)
    degraded_note = ""
    # the pipeline's own deadline, well inside the RQ job timeout (chunked
    # review stops admitting parts near it and skips late LLM stages)
    from ido.review.chunked import _clock

    deadline = _clock() + settings.review_deadline_seconds()

    def time_left() -> float:
        return deadline - _clock()

    def flush_spend() -> None:
        if budget is not None:
            budget.flush(session)

    def checkpoint() -> None:
        flush_spend()
        session.commit()

    def budget_stop(exc: BudgetExceeded | LLMError, stage: str) -> None:
        """A cost cap or an LLM outage stopped an agent stage (TEST-010)."""
        nonlocal degraded_note
        if not degraded_note:
            degraded_note = stop_note(exc, stage=stage)
        record_stop(session, job_id=job.id, exc=exc, stage=stage)
        flush_spend()
        session.commit()

    # -- fetch ---------------------------------------------------------------
    pr_data = github.get_pull(repo_full_name, pull_request.number)
    files_data = github.get_pull_files(repo_full_name, pull_request.number)
    head_sha: str = pr_data.get("head", {}).get("sha", pull_request.head_sha)
    title: str = pr_data.get("title", pull_request.title)
    description: str = pr_data.get("body") or ""
    pull_request.head_sha = head_sha
    pull_request.title = title
    job.commit_sha = head_sha
    from ido.teaching import review as teaching

    teaching.prepare(cfg, repository, pr_data)
    audit(
        session,
        actor=ACTOR,
        action="pr_fetched",
        entity_type="pull_request",
        entity_id=pull_request.id,
        job_id=job.id,
        payload={"head_sha": head_sha, "files": len(files_data), "pipeline": "multi"},
    )
    session.commit()

    # -- incremental re-review / per-PR limits (review/incremental.py) -------
    from ido.review.incremental import merge_still_open, plan_review, remap_earlier, skip_review

    plan = plan_review(
        session,
        job=job,
        pull_request=pull_request,
        repository=repository,
        github=github,
        cfg=cfg,
        pr_data=pr_data,
        files_data=files_data,
    )
    if plan.mode == "skip":
        return skip_review(
            session,
            job=job,
            pull_request=pull_request,
            repository=repository,
            github=github,
            plan=plan,
            post=post,
        )
    # every file of the PR, before an incremental review narrows the list:
    # repository context may read a caller in a PR file this push did not touch
    pr_paths = [str(f.get("filename")) for f in files_data if f.get("filename")]
    files_data = plan.files_data

    scan = scan_injection(title + "\n" + description)
    if scan.detected:
        audit(
            session,
            actor=ACTOR,
            action="injection_detected",
            entity_type="pull_request",
            entity_id=pull_request.id,
            job_id=job.id,
            payload={
                "names": [m["name"] for m in scan.matches],
                "snippets": [m["snippet"] for m in scan.matches][:10],
                "scanned": "title+description",
                "neutralized": True,
            },
        )

    files = parse_files(files_data)
    ctx = build_context(
        repo_full_name=repo_full_name,
        pr_number=pull_request.number,
        title=title,
        description=scan.neutralized,
        head_sha=head_sha,
        files=files,
        max_files=settings.max_files,
        max_changed_lines=settings.max_changed_lines,
        path_allowed=cfg.path_allowed,
    )
    ctx.scope_note = plan.prompt_scope
    ctx.teaching_level = cfg.teaching.level if cfg.teaching is not None else ""
    mcp_info = maybe_enrich(
        session,
        ctx,
        github=github,
        repo_full_name=repo_full_name,
        pr_number=pull_request.number,
        head_sha=head_sha,
    )
    from ido.review.surrounding import attach_surrounding, evidence_text

    surrounding_lines = attach_surrounding(ctx, github, repo_full_name, head_sha)
    if mcp_info is None and settings.context_version == "v1":
        from ido.review.context_v1 import build_related_context

        ctx.related = build_related_context(
            github,
            repo_full_name,
            head_sha,
            ctx,
            max_files=settings.related_files_max,
        )
    audit(
        session,
        actor=ACTOR,
        action="context_built",
        entity_type="review_job",
        entity_id=job.id,
        job_id=job.id,
        payload={
            "files_included": len(ctx.included),
            "files_skipped": len(ctx.skipped),
            "truncated": ctx.truncated,
            "token_estimate": ctx.token_estimate,
            "surrounding_lines": surrounding_lines,
            "repo_config_issues": cfg.issues,
            "scope": plan.meta(reviewed_sha=head_sha),
            "pipeline": "multi",
            "context_version": settings.context_version,
            "related_files": [p for p, _ in ctx.related],
            **({"mcp": mcp_info} if mcp_info is not None else {}),
        },
    )
    session.commit()

    # -- STATIC ANALYSIS (Semgrep/CodeQL; results go to the agents as context)
    # static tools see every changed file .ido.yml allows, also files the LLM
    # budget cut (spec overflow rule: static analysis still covers them)
    static_files = [f for f in files if cfg.path_allowed(f.new_path)]
    static_report = run_static_stage(
        session,
        settings=settings,
        job_id=job.id,
        pull_request_id=pull_request.id,
        github=github,
        repo_full_name=repo_full_name,
        head_sha=head_sha,
        files=static_files,
        ctx=ctx,
    )

    # -- CHUNKED REVIEW of a PR over the single-pass limit (review/chunked.py) -
    chunk_plan, oversize = _plan_chunked(
        session, job=job, files=files, files_data=files_data, cfg=cfg, settings=settings
    )
    # -- STATIC-ONLY DECISION (spec overflow rule; IDO_STATIC_ONLY) -----------
    if chunk_plan is None:
        degraded_note = llm_skip_reason(
            session,
            job_id=job.id,
            files=files,
            path_allowed=cfg.path_allowed,
            static_only=settings.static_only,
            max_lines=settings.full_review_max_lines,
            max_files=settings.full_review_max_files,
        )

    # -- TRIAGE ---------------------------------------------------------------
    chunk_runs: list = []
    overview_flag = False
    chunk_of_draft: dict[int, int] = {}
    specialist_results: dict = {}
    specialist_stops: dict = {}
    if chunk_plan is not None:
        from ido.review import chunked

        overview_scans: list = []
        chunk_runs = chunked.prepare_runs(
            chunk_plan,
            base=ctx,
            static_report=static_report,
            attach_surrounding=lambda c: attach_surrounding(c, github, repo_full_name, head_sha),
            overview_scans=overview_scans,
        )
        if overview_scans:
            overview_flag = True
            audit(
                session,
                actor=ACTOR,
                action="injection_detected",
                entity_type="pull_request",
                entity_id=pull_request.id,
                job_id=job.id,
                payload={
                    "names": sorted({m["name"] for sc in overview_scans for m in sc.matches}),
                    "snippets": [m["snippet"] for m in overview_scans[0].matches][:10],
                    "scanned": "pr_overview (changed file paths, hunk headers)",
                    "neutralized": True,
                },
            )
        judge_usd, judge_tokens = chunked.judge_estimate(router, settings, chunk_plan)
        cap = settings.max_usd_per_run
        if settings.chunked_max_usd_per_pr > 0:
            cap = min(cap, settings.chunked_max_usd_per_pr)
            if budget is not None:
                # a hard cap on every call of this review, not only on admissions
                budget.tighten_run_cap(cap)
        try:
            if budget is not None:
                budget.preflight()
        except BudgetExceeded as exc:
            # a shared cap is already spent: no part can run
            record_stop(session, job_id=job.id, exc=exc, stage="part 1 triage")
            for r in chunk_runs:
                r.status, r.reason = "budget", exc.cap
        chunked.run_chunk_agents(
            chunk_runs,
            router=router,
            cfg=cfg,
            settings=settings,
            budget=chunked.ChunkBudget(
                guard=budget,
                judge_usd=judge_usd,
                judge_tokens=judge_tokens,
                deadline=deadline,
                part_seconds=settings.chunk_part_seconds,
                tail_seconds=settings.chunk_tail_seconds,
            ),
            parallelism=settings.chunk_parallelism,
            # after each part, on this thread: spend reaches llm_spend at once, so
            # a crash or a timeout kill cannot hide it from the retry's budget
            on_part_done=lambda _run: checkpoint(),
        )
        triage, specialist_results = chunked.aggregate(chunk_runs)
        roles = list(triage.output.run_specialists)
        chunk_of_draft = {id(d): r.index for r in chunk_runs for d in r.drafts()}
        for r in chunk_runs:
            for stage, stop in r.stops.items():
                record_stop(session, job_id=job.id, exc=stop, stage=f"part {r.index} {stage}")
        degraded_note = chunked.stop_note(chunk_runs)
        audit(
            session,
            actor=ACTOR,
            action="chunked_review_completed",
            entity_type="review_job",
            entity_id=job.id,
            job_id=job.id,
            payload={
                "parts": [
                    {
                        "index": r.index,
                        "status": r.status,
                        "reason": r.reason,
                        "roles": r.roles,
                        "drafts": len(r.drafts()),
                        "planned_usd": round(r.agents_usd + r.verifier_usd, 6),
                    }
                    for r in chunk_runs
                ],
                "spent_usd": budget.run_usd if budget is not None else None,
                "cap_usd": cap,
            },
        )
        session.commit()
    elif degraded_note:
        triage = TriageResult(
            output=TriageOutput(pr_type="code"),
            prompt_version="n/a",
            usage=LLMUsage(model="none (static only)"),
        )
        roles = []
    else:
        try:
            if budget is not None:
                budget.preflight()
            triage = run_triage(router.for_role("triage"), ctx)
            roles = selected_specialists(triage, ctx)
            # a category turned off in .ido.yml: its specialist is not run (no cost)
            roles = [r for r in roles if cfg.category_allowed(r)]
            # money and data-loss guard: the focused "money" specialist runs on
            # PRs that touch money or schema code (ido.moneyguard.model)
            if ctx.money_focus and roles:
                from ido.moneyguard.model import ROLE as MONEY_ROLE

                roles.append(MONEY_ROLE)
        except (BudgetExceeded, LLMError) as exc:
            triage = TriageResult(
                output=TriageOutput(pr_type="code"),
                prompt_version="n/a",
                usage=LLMUsage(
                    model="none (budget)" if isinstance(exc, BudgetExceeded) else "none (LLM down)"
                ),
            )
            roles = []
            budget_stop(exc, "triage")
    flush_spend()
    audit(
        session,
        actor=ACTOR,
        action="triage_completed",
        entity_type="review_job",
        entity_id=job.id,
        job_id=job.id,
        payload={
            "pr_type": triage.output.pr_type,
            "risk_areas": triage.output.risk_areas,
            "specialists": roles,
            "usage": triage.usage.cost_dict(),
        },
    )
    session.commit()

    # -- REPOSITORY CONTEXT (review/repo_context.py): only when specialists
    # run; triage and the judge never see it, specialists and the verifier do
    from ido.review.repo_context import attach_repo_context, extra_cost

    repo_ctx_meta: dict = {"enabled": False, "reason": "no specialists"}
    if chunk_plan is not None:
        repo_ctx_meta = {"enabled": False, "reason": "chunked review"}
    elif roles:
        repo_ctx_meta = attach_repo_context(
            ctx,
            github,
            repo_full_name,
            head_sha,
            cfg=cfg,
            pr_paths=pr_paths,
            agent_calls=len(roles) + 1,  # every specialist + the verifier
        )

    # -- SPECIALISTS (parallel; skipped entirely for docs-only PRs) -----------
    if chunk_plan is None:
        specialist_results, specialist_stops = run_specialists_routed(router, ctx, roles)
    if specialist_stops:
        down = [r for r, e in specialist_stops.items() if isinstance(e, LLMError)]
        if down and specialist_results and len(down) == len(specialist_stops):
            # partial outage: the other agents' review is still posted
            for role in down:
                record_stop(
                    session, job_id=job.id, exc=specialist_stops[role], stage=f"{role} specialist"
                )
            if not degraded_note:
                degraded_note = (
                    f"Partial AI review: the {', '.join(down)} specialist(s) could not run "
                    "(the language model was unavailable). Findings below come from the "
                    "other agents and static analysis."
                )
            session.commit()
        else:
            first_role, first_exc = next(iter(specialist_stops.items()))
            budget_stop(first_exc, f"{first_role} specialist")
    flush_spend()
    drafts = []
    for agent in specialist_results.values():
        drafts.extend(agent.output.findings)
    # money-guard candidates (lower-confidence rules): verified like agent
    # findings (G0 -> G2 -> judge) when the AI review ran; otherwise stored
    # unposted, never trusted (static_analysis/fusion.py)
    guard_of: dict[int, StaticFinding] = {}
    guard_unverified: list[GatedFinding] = []
    if specialist_results:
        part_of = chunk_plan.chunk_of() if chunk_plan is not None else {}
        for draft, sf in candidate_drafts(static_report):
            drafts.append(draft)
            guard_of[id(draft)] = sf
            if chunk_plan is not None and sf.file_path in part_of:
                chunk_of_draft[id(draft)] = part_of[sf.file_path]
    else:
        guard_unverified = unverified_candidates(static_report, static_files)
    injection_flag = triage.output.injection_flag or any(
        a.output.injection_flag for a in specialist_results.values()
    )
    audit(
        session,
        actor=ACTOR,
        action="specialists_completed",
        entity_type="review_job",
        entity_id=job.id,
        job_id=job.id,
        payload={
            "roles": list(specialist_results),
            "skipped_for_budget": list(specialist_stops),
            "drafts": len(drafts),
            "model_injection_flag": injection_flag,
            "usage": {role: a.usage.cost_dict() for role, a in specialist_results.items()},
            "repo_context": repo_ctx_meta,
        },
    )
    session.commit()

    # -- G0 --------------------------------------------------------------------
    max_inline = (
        cfg.max_inline_comments
        if cfg.max_inline_comments is not None
        else settings.review_max_inline_comments
    )
    # chunked: anchors are checked against every reviewed file's full diff
    gate_files = (
        [f for f in files if f.new_path in chunk_plan.chunk_of()]
        if chunk_plan is not None
        else ctx.included
    )
    surrounding = (
        [s for r in chunk_runs for s in r.ctx.surrounding]
        if chunk_plan is not None
        else ctx.surrounding
    )
    gate = run_gate(
        drafts,
        gate_files,
        min_confidence=settings.min_confidence_for("multi"),
        max_inline_comments=max_inline,
        require_evidence=settings.review_require_evidence,
        extra_evidence=evidence_text(surrounding),
        policy=settings.gate_policy,
    )
    for g in list(gate.postable):
        if not cfg.severity_allowed(g.draft.severity):
            g.gate_status = "rejected"
            g.rejection_reason = f"below repo severity threshold ({cfg.severity_threshold})"
            g.checks.append(
                CheckRecord(
                    "repo_severity_threshold",
                    CheckResult.fail,
                    {"threshold": cfg.severity_threshold},
                )
            )
    audit(
        session,
        actor=ACTOR,
        action="gate_completed",
        entity_type="review_job",
        entity_id=job.id,
        job_id=job.id,
        payload={
            "passed": len(gate.postable),
            "rejected": len(gate.rejected),
        },
    )
    session.commit()

    # -- STATIC/LLM FUSION: static findings are authoritative (they skip G2 and
    # the judge); LLM findings on the same line + class fold into them
    role_of = {id(d): role for role, a in specialist_results.items() for d in a.output.findings}
    for g in gate.gated:
        guard_sf = guard_of.get(id(g.draft))
        if guard_sf is not None:
            role_of[id(g.draft)] = "money"
            g.provenance = guard_provenance(guard_sf)
    gate.gated.extend(guard_unverified)
    guard_gated = [g for g in gate.gated if id(g.draft) in guard_of] + guard_unverified
    money_keys = {g.external_key for g in gate.gated if role_of.get(id(g.draft)) == "money"}
    fusion = fuse(
        gate,
        static_report,
        static_files,
        agent_of=lambda g: f"{role_of.get(id(g.draft), 'LLM').capitalize()} agent",
    )
    fusion.candidates = guard_gated
    if fusion.static or fusion.merges:
        audit(
            session,
            actor=ACTOR,
            action="static_fusion_completed",
            entity_type="review_job",
            entity_id=job.id,
            job_id=job.id,
            payload=fusion.audit_payload(),
        )
        session.commit()

    # -- .ido.yml skip_categories: never posted, never sent to G2 ------------------
    from ido.verify.repo_filters import apply_category_filter, categories_off_note

    apply_category_filter(
        session, cfg=cfg, job_id=job.id, findings=list(gate.postable) + list(fusion.static)
    )
    # incremental re-review: hunks outside this push were read-only context
    from ido.review.incremental import apply_incremental_scope

    apply_incremental_scope(plan, list(gate.postable) + list(fusion.static))

    # -- LEARNINGS v0: suppress repeat false positives before spending G2 ------
    # (verifier rejections and human dismissals; static findings too, so a
    # Semgrep hit a reviewer marked false positive is not re-posted)
    if settings.learnings_enabled:
        from ido.verify.learnings import apply_suppressions

        apply_suppressions(
            session,
            repository_id=repository.id,
            job_id=job.id,
            findings=list(gate.postable) + list(fusion.static),
        )

    # -- NO REPEATS: a finding already posted on an earlier commit of this PR and
    # still open is not posted again, and costs no G2/judge tokens
    repeats: list[Repeat] = []
    if settings.review_skip_repeats:
        repeats = apply_repeat_suppression(
            session,
            pull_request_id=pull_request.id,
            head_sha=head_sha,
            job_id=job.id,
            findings=list(gate.postable) + list(fusion.static),
            remap=remap_earlier(plan),
        )

    # -- G2 SKEPTICAL VERIFIER (batched; cross-model when routed) ---------------
    survivors = list(gate.postable)
    verifier_result = None
    if survivors:
        if chunk_plan is not None:
            from ido.review.chunked import TimeBudget, run_chunk_verifiers

            verifier_result, verifier_stops = run_chunk_verifiers(
                router,
                chunk_runs,
                survivors,
                chunk_of_draft,
                parallelism=settings.chunk_parallelism,
                time_left=time_left,
            )
            for idx, stop in verifier_stops.items():
                if isinstance(stop, TimeBudget):
                    _record_time_stop(session, job, stage=f"part {idx} verifier")
                else:
                    record_stop(session, job_id=job.id, exc=stop, stage=f"part {idx} verifier")
            if verifier_stops and not degraded_note:
                parts = ", ".join(str(i) for i in sorted(verifier_stops))
                why = (
                    "stopped: time budget"
                    if all(isinstance(e, TimeBudget) for e in verifier_stops.values())
                    else "review budget, language model or time budget"
                )
                degraded_note = (
                    f"Partial AI review: the verifier could not run for part(s) {parts} "
                    f"({why}); their AI findings were not posted."
                )
            session.commit()
        else:
            try:
                verifier_result = run_verifier(router.for_role("verifier"), ctx, survivors)
            except (BudgetExceeded, LLMError) as exc:
                budget_stop(exc, "verifier")
        flush_spend()
        confirmed = plausible = rejected = uncertain = 0
        for g in survivors:
            verdict, justification = (
                verifier_result.verdicts.get(g.external_key, ("UNCERTAIN", "no verdict returned"))
                if verifier_result is not None
                else ("UNCERTAIN", "verifier did not run (budget or LLM outage): not posted")
            )
            g.verifier = {"verdict": verdict, "justification": justification}
            if verdict == "CONFIRMED":
                confirmed += 1
            elif verdict == "PLAUSIBLE":
                plausible += 1
                g.soften = True
            elif verdict == "REJECTED":
                rejected += 1
                g.gate_status = "rejected"
                g.rejection_reason = f"verifier: REJECTED — {justification[:200]}"
            else:
                uncertain += 1
                g.gate_status = "uncertain"
                g.rejection_reason = f"verifier: {verdict} — {justification[:200]}"
        audit(
            session,
            actor=ACTOR,
            action="verifier_completed",
            entity_type="review_job",
            entity_id=job.id,
            job_id=job.id,
            payload={
                "confirmed": confirmed,
                "plausible": plausible,
                "rejected": rejected,
                "uncertain": uncertain,
                "usage": verifier_result.usage.cost_dict() if verifier_result else None,
            },
        )
        session.commit()

        # learnings v0: remember what the verifier rejected
        if settings.learnings_enabled and rejected:
            from ido.verify.learnings import record_rejection

            for g in survivors:
                if g.verifier.get("verdict") == "REJECTED":
                    learning = record_rejection(
                        session,
                        repository_id=repository.id,
                        g=g,
                        source_ref=g.external_key,
                    )
                    audit(
                        session,
                        actor=ACTOR,
                        action="learning_recorded",
                        entity_type="learning",
                        entity_id=learning.id if learning else "duplicate",
                        job_id=job.id,
                        payload={"finding": g.external_key, "file": g.draft.file_path},
                    )
            session.commit()

        # G3 static corroboration: evidence only, never a verdict
        from ido.verify.static import corroborate

        for key, corr in corroborate(survivors, gate_files).items():
            g = next(x for x in survivors if x.external_key == key)
            g.verifier = {**g.verifier, "corroboration": corr.signals}
            g.checks.append(
                CheckRecord(
                    "g3_static",
                    CheckResult.warn,
                    {"signals": corr.signals, "lines": corr.lines},
                )
            )
        if any(x.verifier.get("corroboration") for x in survivors):
            audit(
                session,
                actor=ACTOR,
                action="g3_corroborated",
                entity_type="review_job",
                entity_id=job.id,
                job_id=job.id,
                payload={
                    "findings": [
                        {"key": x.external_key, "signals": x.verifier.get("corroboration")}
                        for x in survivors
                        if x.verifier.get("corroboration")
                    ]
                },
            )
            session.commit()

    if chunk_plan is not None:
        # one comment per root cause across parts, among the findings that
        # SURVIVED the verifier (a rejected representative loses nothing)
        from ido.review.chunked import dedupe_across_chunks

        folded = dedupe_across_chunks(
            [g for g in survivors if g.passed],
            chunk_of_draft,
            still_open=[
                g for g in gate.gated if any(c.check_name == "repeat_of_open" for c in g.checks)
            ],
        )
        if folded:
            audit(
                session,
                actor=ACTOR,
                action="cross_chunk_deduped",
                entity_type="review_job",
                entity_id=job.id,
                job_id=job.id,
                payload={"folded": folded},
            )
            session.commit()
    keepers = [g for g in survivors if g.passed]

    # -- JUDGE (rank/final severity/summary; code enforces the budget) -----------
    judge_result = None
    posted: list[GatedFinding] = []
    if keepers:
        judge_ctx = ctx
        if chunk_plan is not None:
            from ido.review.chunked import judge_context

            judge_ctx = judge_context(
                chunk_runs, chunk_plan, ctx, keepers, max_lines=settings.chunk_lines
            )
        try:
            if chunk_plan is not None and time_left() < 0:
                _record_time_stop(session, job, stage="judge")  # code ranks instead
                session.commit()
            else:
                judge_result = run_judge(router.for_role("judge"), judge_ctx, keepers)
        except (BudgetExceeded, LLMError) as exc:
            if chunk_plan is not None:
                # the parts were reviewed and verified: code ranks instead
                record_stop(session, job_id=job.id, exc=exc, stage="judge")
                session.commit()
            else:
                budget_stop(exc, "judge")
        flush_spend()
        by_key = {g.external_key: g for g in keepers}
        posted_keys: list[str] = []
        if judge_result is None:  # budget: code ranks (gate order) instead
            posted_keys = [g.external_key for g in keepers]
        for decision in judge_result.output.decisions if judge_result else []:
            found = by_key.get(decision.external_key)
            if found is None:
                continue
            if decision.severity and decision.severity != found.draft.severity.value:
                found.draft = found.draft.__class__(
                    **{**found.draft.model_dump(), "severity": decision.severity}
                )
            if not decision.post:
                found.checks.append(
                    CheckRecord("judge_post", CheckResult.warn, {"dropped_by": "judge"})
                )
                continue
            found.soften = found.soften or decision.soften
            posted_keys.append(decision.external_key)
        posted = [by_key[k] for k in posted_keys if k in by_key][:max_inline]
        audit(
            session,
            actor=ACTOR,
            action="judge_completed",
            entity_type="review_job",
            entity_id=job.id,
            job_id=job.id,
            payload={
                "post": [g.external_key for g in posted],
                "usage": judge_result.usage.cost_dict() if judge_result else None,
            },
        )
        session.commit()

    # a model answer that lost items to the contract salvage (or kept nothing) makes
    # the review incomplete: never "found nothing", never a green check
    if not degraded_note:
        degraded_note = contract_loss_note(
            [a.usage for a in specialist_results.values()]
            + [
                verifier_result.usage if verifier_result is not None else None,
                judge_result.usage if judge_result is not None else None,
            ]
        )
    # static findings join the stored set and lead the post list
    posted = fusion.attach(
        gate, posted, max_inline=max_inline, severity_allowed=cfg.severity_allowed
    )[:max_inline]
    audit(
        session,
        actor=ACTOR,
        action="review_planned",
        entity_type="review_job",
        entity_id=job.id,
        job_id=job.id,
        payload={"pipeline": "multi", "post": [g.external_key for g in posted]},
    )

    # -- STORE --------------------------------------------------------------------
    review = Review(
        review_job_id=job.id,
        pull_request_id=pull_request.id,
        commit_sha=head_sha,
        summary="",
        models={
            **_models_meta(triage, specialist_results, verifier_result, judge_result),
            "routing": router.table(),
            "budget": budget.summary() if budget is not None else None,
            "incremental": {
                **plan.meta(
                    reviewed_sha=head_sha, cost_usd=budget.run_usd if budget is not None else 0.0
                ),
                # files cut by the review budget were not read: not a full baseline
                "truncated": (
                    not chunked.fully_covered(chunk_plan, chunk_runs)
                    if chunk_plan is not None
                    else ctx.truncated
                ),
            },
            **(
                {"chunked": {**chunk_plan.meta(), "parts": _parts_meta(chunk_runs)}}
                if chunk_plan is not None
                else {}
            ),
            "degraded": (
                ("partial" if degraded_note.startswith("Partial") else "static_only")
                if degraded_note
                else None
            ),
            "repo_context": {
                **repo_ctx_meta,
                **extra_cost(
                    int(repo_ctx_meta.get("tokens") or 0),
                    [a.usage for a in specialist_results.values()]
                    + ([verifier_result.usage] if verifier_result is not None else []),
                ),
            },
        },
        status=ReviewStatus.draft.value,
    )
    session.add(review)
    session.flush()

    rows: dict[str, Finding] = {}
    for g in gate.gated:
        finding = Finding(
            review_id=review.id,
            external_key=g.external_key,
            category=g.draft.category.value,
            severity=g.draft.severity.value,
            file_path=g.draft.file_path,
            line_start=g.draft.line_start,
            line_end=g.draft.line_end,
            anchor_sha=head_sha,
            hunk_header=g.hunk_header,
            title=g.draft.title,
            description=g.draft.description,
            evidence={"quotes": g.draft.evidence, "verifier": g.verifier or None},
            suggested_fix=g.draft.suggested_fix,
            confidence=g.draft.confidence,
            gate_status=g.gate_status,
            gate_reason={"rejection": g.rejection_reason} if g.rejection_reason else {},
        )
        session.add(finding)
        session.flush()
        rows[g.external_key] = finding
        for c in g.checks:
            session.add(
                GateCheck(
                    finding_id=finding.id,
                    check_name=c.check_name,
                    result=c.result.value,
                    detail=c.detail,
                )
            )
        if g.verifier:
            session.add(
                GateCheck(
                    finding_id=finding.id,
                    check_name="g2_verifier",
                    result=_VERDICT_CHECK.get(
                        str(g.verifier.get("verdict")), CheckResult.warn
                    ).value,
                    detail={
                        "verdict": g.verifier.get("verdict"),
                        "justification": str(g.verifier.get("justification", ""))[:500],
                    },
                )
            )
    review.models = persist_static(
        session,
        report=static_report,
        fusion=fusion,
        rows=rows,
        pull_request_id=pull_request.id,
        job_id=job.id,
        review_id=review.id,
        commit_sha=head_sha,
        review_models=review.models,
    )
    teaching.annotate(session, cfg, rows)
    session.commit()
    result.review_id = review.id
    result.stored_findings = len(gate.gated)
    result.rejected_findings = len(gate.rejected) - len(repeats)

    # -- PROOF: a failing test for each serious posted finding (ido.proof) ---------
    # A posting review never waits on a proof: the comment goes out first and
    # the proofs run after it as their own queued job (ido.proof.jobs), which
    # edits each comment when its proof finishes. A review that posts nothing
    # (review-local, the bench) has no comment to wait on: proofs run here.
    from ido.proof.jobs import pending_count, schedule_proofs
    from ido.proof.stage import run_proof_stage

    base_sha_for_proof = pr_data.get("base", {}).get("sha") or pull_request.base_sha or ""
    proofs_pending = pending_count(settings, cfg, posted) if post else 0
    if not post:
        proof_meta = run_proof_stage(
            session,
            job_id=job.id,
            repo_full_name=repo_full_name,
            github=github,
            head_sha=head_sha,
            base_sha=base_sha_for_proof,
            findings=posted,
            rows=rows,
            client=router.for_role("proof"),
            cfg=cfg,
            settings=settings,
            time_left=time_left,
        )
        if proof_meta.get("enabled"):
            review.models = {**review.models, "proof": proof_meta}
    checkpoint()

    total_usage: dict = {"models": []}
    usage_sources = [triage.usage]
    usage_sources.extend(a.usage for a in specialist_results.values())
    if verifier_result is not None:
        usage_sources.append(verifier_result.usage)
    if judge_result is not None:
        usage_sources.append(judge_result.usage)
    for usage_src in usage_sources:
        u = usage_src.cost_dict()
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            total_usage[key] = total_usage.get(key, 0) + int(u.get(key, 0))
        total_usage["models"].append(u.get("model", ""))

    coverage = ""
    if chunk_plan is not None:
        coverage = chunked.coverage_note(
            chunk_plan,
            chunk_runs,
            lines=oversize[1],
            files=oversize[2],
            max_lines=settings.full_review_max_lines,
            max_files=settings.full_review_max_files,
        )

    def compose_summary(now_posted: list[GatedFinding]) -> str:
        return teaching.finish_summary(cfg, _summary(now_posted), now_posted)

    run_cost = sum(u.cost_usd for u in usage_sources)
    run_models = receipt_model([u.model for u in usage_sources])

    def receipt(now_posted: list[GatedFinding]) -> Receipt:
        return Receipt(
            findings=len(now_posted),
            cost_usd=budget.summary()["cost_usd"] if budget is not None else run_cost,
            model=run_models,
            seconds=time.monotonic() - started,
        )

    def _summary(now_posted: list[GatedFinding]) -> str:
        return format_summary(
            receipt=receipt(now_posted),
            repo_full_name=repo_full_name,
            head_sha=head_sha,
            categories_off_note=categories_off_note(cfg),
            postable=now_posted,
            rejected_count=result.rejected_findings,
            # chunked: the coverage block says what was read, cut or skipped
            truncated=ctx.truncated if chunk_plan is None else False,
            skipped=ctx.skipped if chunk_plan is None else [],
            coverage_note=coverage,
            # The PR note claims instruction-like text was found in the PR title/description, so it
            # is shown only when the deterministic scan of that text found it. A model's own
            # injection_flag is kept in the agent output and audit trail, not posted: on 13 Nov a
            # clean PR got the note because an agent flagged ordinary code.
            injection_flag=scan.detected or overview_flag,
            model_summary=teaching.model_text(
                cfg, (judge_result.output.summary if judge_result else "")
            ),
            prompt_version=(judge_result.prompt_version if judge_result else "n/a"),
            model_id=(judge_result.usage.model if judge_result else "multi"),
            degraded_note=degraded_note,
            static_line=static_report.summary_line(),
            money_line=static_report.money_line(*_money_counts(now_posted, money_keys)),
            still_open=merge_still_open(still_open_lines(repeats), plan.carried),
            scope_note=plan.note,
            proofs_pending=proofs_pending,
        )

    summary = compose_summary(posted)
    review.summary = summary
    total_usage = usage_with_budget(total_usage, budget)
    job.usage = total_usage
    result.usage = total_usage

    if not post:
        audit(
            session,
            actor=ACTOR,
            action="review_stored",
            entity_type="review",
            entity_id=review.id,
            job_id=job.id,
            payload={"posted": False, "mode": "local", "pipeline": "multi"},
        )
        session.commit()
        result.summary = summary
        return result

    # -- G1: re-check head right before posting -----------------------------------
    head_now = (
        github.get_pull(repo_full_name, pull_request.number).get("head", {}).get("sha", head_sha)
    )
    if head_now != head_sha:
        fresh_files = parse_files(github.get_pull_files(repo_full_name, pull_request.number))
        audit(
            session,
            actor=ACTOR,
            action="head_moved",
            entity_type="review_job",
            entity_id=job.id,
            job_id=job.id,
            payload={"was": head_sha, "now": head_now},
        )
        reanchor_outcome = reanchor(posted, fresh_files, current_head_sha=head_now)
        _apply_reanchor(session, job, rows, reanchor_outcome, head_now, action="finding")
        posted = reanchor_outcome.kept + reanchor_outcome.reanchored
        head_sha = head_now
        review.commit_sha = head_sha
        pull_request.head_sha = head_sha
        job.commit_sha = head_sha
        summary = compose_summary(posted)
        review.summary = summary
        session.commit()

    # pre-post claim (review/post_claim.py): a second job on this head (a forced
    # `/ido review` next to the webhook review) stops HERE, before any GitHub call
    already = claim_post(
        session,
        review,
        job=job,
        github=github,
        repo_full_name=repo_full_name,
        pr_number=pull_request.number,
    )
    if already is not None:
        review.status = ReviewStatus.skipped.value
        audit(
            session,
            actor=ACTOR,
            action="review_skipped_duplicate",
            entity_type="review",
            entity_id=review.id,
            job_id=job.id,
            payload={"already_posted_review_id": already.id},
        )
        session.commit()
        result.summary = summary
        return result

    posted_inline: list[InlineComment] = [
        (
            g.draft.file_path,
            g.draft.line_start,
            format_inline_comment(g, cfg.teaching),
            g.external_key,
        )
        for g in posted
    ]
    try:
        try:
            outcome = post_review(
                github,
                repo_full_name=repo_full_name,
                pr_number=pull_request.number,
                summary=summary,
                inline=[(p, ln, body) for p, ln, body, _ in posted_inline],
                commit_id=head_sha,
            )
        except GitHubError as exc:
            if exc.status != 422:
                raise
            audit(
                session,
                actor=ACTOR,
                action="post_stale_422",
                entity_type="review",
                entity_id=review.id,
                job_id=job.id,
                payload={"attempt": 1},
            )
            fresh_files = parse_files(github.get_pull_files(repo_full_name, pull_request.number))
            reanchor_422 = reanchor(posted, fresh_files, current_head_sha=head_sha)
            _apply_reanchor(session, job, rows, reanchor_422, head_sha, action="finding_422")
            posted = reanchor_422.kept + reanchor_422.reanchored
            summary = compose_summary(posted)
            review.summary = summary
            posted_inline = [
                (
                    g.draft.file_path,
                    g.draft.line_start,
                    format_inline_comment(g, cfg.teaching),
                    g.external_key,
                )
                for g in posted
            ]
            session.commit()
            outcome = post_review(
                github,
                repo_full_name=repo_full_name,
                pr_number=pull_request.number,
                summary=summary,
                inline=[(p, ln, body) for p, ln, body, _ in posted_inline],
                commit_id=head_sha,
            )
    except BaseException as exc:
        # a 4xx frees the head; an unclear outcome keeps it (post_claim.py)
        settle_failed_post(session, review, exc, job=job)
        raise

    if outcome.posted:
        review.status = ReviewStatus.posted.value
        review.comment_id = outcome.review_id
        keys_posted = {k for _, _, _, k in posted_inline}
        for key, row in rows.items():
            if key in keys_posted:
                row.comment_id = outcome.review_id
        audit(
            session,
            actor=ACTOR,
            action="review_posted",
            entity_type="review",
            entity_id=review.id,
            job_id=job.id,
            payload={
                "github_review_id": outcome.review_id,
                "inline_comments": len(posted_inline),
                "commit_sha": head_sha,
                "pipeline": "multi",
            },
        )
        # The review is on GitHub now: record it before anything else can fail,
        # so an RQ retry finds it (the "already posted" check) and never posts twice.
        job.status = JobStatus.succeeded.value
        session.commit()
        # each finding's own comment id, so the proof job edits by id (never
        # by reading a footer back out of a comment that model text is part of)
        ids = inline_comment_ids(
            github,
            repo_full_name=repo_full_name,
            pr_number=pull_request.number,
            review_id=outcome.review_id or 0,
            posted=posted_inline,
        )
        for key, comment_id in ids.items():
            if key in rows:
                rows[key].inline_comment_id = comment_id
        session.commit()
        publish_check_run(  # never raises
            session,
            github,
            job=job,
            repo_full_name=repo_full_name,
            head_sha=head_sha,
            postable=posted,
            receipt=lambda: receipt(posted),
            enabled=settings.check_run_enabled,
            fail_on=settings.check_run_fail_on,
            incomplete=bool(degraded_note) and not settings.static_only,
            incomplete_conclusion=settings.check_incomplete_conclusion,
            review=review,
        )
    else:
        review.status = ReviewStatus.failed.value
    job.status = JobStatus.succeeded.value
    session.commit()

    if outcome.posted:
        # proofs run after the comment, as their own job (never delays it)
        schedule_proofs(
            session,
            review=review,
            job_id=job.id,
            findings=posted,
            cfg=cfg,
            settings=settings,
            head_sha=head_sha,
            base_sha=base_sha_for_proof,
        )

    result.posted = outcome.posted
    result.posted_inline = len(posted_inline)
    result.summary = summary
    return result


def _money_counts(posted: list[GatedFinding], money_keys: set[str]) -> tuple[int, int]:
    """(high, other) posted findings that came from the money specialist."""
    mine = [g for g in posted if g.external_key in money_keys]
    high = sum(
        1
        for g in mine
        if str(getattr(g.draft.severity, "value", g.draft.severity)) in ("critical", "high")
    )
    return high, len(mine) - high


def _models_meta(triage, specialist_results, verifier_result, judge_result) -> dict:
    """Full attribution: every role's prompt version + usage lands in the review."""
    meta: dict = {"pipeline": "multi"}
    meta["triage"] = {
        "prompt_version": triage.prompt_version,
        "pr_type": triage.output.pr_type,
        "usage": triage.usage.cost_dict(),
    }
    meta["specialists"] = {
        role: {
            "prompt_version": a.prompt_version,
            "drafts": len(a.output.findings),
            "usage": a.usage.cost_dict(),
        }
        for role, a in specialist_results.items()
    }
    if verifier_result is not None:
        meta["verifier"] = {
            "prompt_version": verifier_result.prompt_version,
            "usage": verifier_result.usage.cost_dict(),
        }
    if judge_result is not None:
        meta["judge"] = {
            "prompt_version": judge_result.prompt_version,
            "usage": judge_result.usage.cost_dict(),
        }
    return meta


def _plan_chunked(
    session: Session,
    *,
    job: ReviewJob,
    files: list,
    files_data: list[dict],
    cfg: RepoConfig,
    settings,  # noqa: ANN001 - Settings
):  # noqa: ANN202 - (ChunkPlan | None, (over, lines, files))
    """A chunk plan when this PR is over the single-pass limit and chunked
    review is on (server IDO_CHUNKED_REVIEW and .ido.yml chunked_review);
    None keeps the normal path, including the static-only fallback."""
    from ido.review.degrade import is_oversized

    no = (False, 0, 0)
    if settings.static_only or not settings.chunked_review or cfg.chunked_review is False:
        return None, no
    oversize = is_oversized(
        files,
        path_allowed=cfg.path_allowed,
        max_lines=settings.full_review_max_lines,
        max_files=settings.full_review_max_files,
    )
    if not oversize[0]:
        return None, oversize
    from ido.review.chunking import plan_chunks

    max_chunks = settings.max_review_chunks
    if cfg.max_review_chunks is not None:
        max_chunks = min(max_chunks, cfg.max_review_chunks)
    plan = plan_chunks(
        files,
        files_data=files_data,
        path_allowed=cfg.path_allowed,
        chunk_lines=settings.chunk_lines,
        chunk_files=settings.chunk_files,
        max_chunks=max(1, max_chunks),
        max_total_lines=settings.max_chunked_lines,
        max_file_lines=settings.full_review_max_lines,
    )
    if not plan.chunks:
        return None, oversize
    audit(
        session,
        actor=ACTOR,
        action="chunked_review_planned",
        entity_type="review_job",
        entity_id=job.id,
        job_id=job.id,
        payload={
            "changed_lines": oversize[1],
            "files": oversize[2],
            "max_lines": settings.full_review_max_lines,
            "max_files": settings.full_review_max_files,
            **plan.meta(),
        },
    )
    session.commit()
    return plan, oversize


def _parts_meta(runs: list) -> list[dict]:
    return [
        {
            "index": r.index,
            "status": r.status,
            "reason": r.reason,
            "roles": r.roles,
            "files": r.chunk.paths,
            "lines": r.chunk.lines,
        }
        for r in runs
    ]


def _record_time_stop(session: Session, job: ReviewJob, *, stage: str) -> None:
    audit(
        session,
        actor=ACTOR,
        action="time_budget_stop",
        entity_type="review_job",
        entity_id=job.id,
        job_id=job.id,
        payload={"stage": stage, "deadline_seconds": get_settings().review_deadline_seconds()},
    )

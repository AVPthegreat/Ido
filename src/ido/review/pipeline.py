"""The review pipeline: fetch → context → reviewer → gate → store → post.

One function, the exact chain from plan Section 3 (steps 4–8). The webhook
endpoint owns steps 1–3. Every step commits its audit event when it commits
its work, so the trail shows progress even when a later step fails.

Phase 2 additions: repo config (.ido.yml) enforcement incl. kill switch,
injection scanning + neutralization of PR prose, G1 staleness re-anchoring
before posting, and one 422 re-anchor retry on the post itself.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import get_settings
from ido.db.models import (
    CheckResult,
    Finding,
    GateCheck,
    GateStatus,
    JobStatus,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
    ReviewStatus,
    utcnow,
)
from ido.github.client import GitHubClient, GitHubError
from ido.github.fake import FakeGitHubClient
from ido.llm.budget import BudgetExceeded, BudgetGuard
from ido.llm.client import LLMClient, LLMError
from ido.llm.router import ModelRouter
from ido.mcp.enrich import maybe_enrich
from ido.repo_config import RepoConfig
from ido.review.agents import run_reviewer
from ido.review.check_run import publish_check_run
from ido.review.context import build_context
from ido.review.diffmodel import parse_files
from ido.review.post_claim import claim_post, settle_failed_post
from ido.review.poster import (
    Receipt,
    format_inline_comment,
    format_summary,
    inline_comment_ids,
    post_review,
)
from ido.security.injection import scan as scan_injection
from ido.static_analysis.fusion import fuse, unverified_candidates
from ido.static_analysis.stage import persist_static, run_static_stage
from ido.verify.gate import GatedFinding, run_gate
from ido.verify.repeats import Repeat, apply_repeat_suppression, still_open_lines
from ido.verify.staleness import ReanchorOutcome, reanchor

ACTOR = "ido-worker"

# (path, line, comment_body, external_key) for one inline comment
InlineComment = tuple[str, int, str, str]


@dataclass
class PipelineResult:
    review_id: int | None = None
    posted: bool = False
    posted_inline: int = 0
    stored_findings: int = 0
    rejected_findings: int = 0
    usage: dict = field(default_factory=dict)
    summary: str = ""


def _record_check(
    session: Session, finding: Finding, name: str, result: CheckResult, detail: dict | None = None
) -> None:
    session.add(
        GateCheck(finding_id=finding.id, check_name=name, result=result.value, detail=detail or {})
    )


def _apply_reanchor(
    session: Session,
    job: ReviewJob,
    rows: dict[str, Finding],
    outcome: ReanchorOutcome,
    new_sha: str,
    action: str,
) -> None:
    """Persist + audit a staleness re-anchor result onto the finding rows."""
    for g in outcome.reanchored:
        row = rows.get(g.external_key)
        if row is not None:
            row.line_start = g.draft.line_start
            row.line_end = g.draft.line_end
            row.hunk_header = g.hunk_header
            row.anchor_sha = new_sha
            _record_check(session, row, "staleness", CheckResult.warn, {"reanchored": True})
        audit(
            session,
            actor=ACTOR,
            action=f"{action}_reanchored",
            entity_type="finding",
            entity_id=g.external_key,
            job_id=job.id,
            payload={"new_line": g.draft.line_start, "head_sha": new_sha},
        )
    for g, reason in outcome.dropped:
        row = rows.get(g.external_key)
        if row is not None:
            row.gate_status = GateStatus.rejected.value
            row.gate_reason = {"rejection": f"stale anchor: {reason}"}
            _record_check(session, row, "staleness", CheckResult.fail, {"reason": reason})
        audit(
            session,
            actor=ACTOR,
            action=f"{action}_dropped_stale",
            entity_type="finding",
            entity_id=g.external_key,
            job_id=job.id,
            payload={"reason": reason},
        )


def _kill_switch_skip(
    session: Session, job: ReviewJob, pull_request: PullRequest, repository: Repository
) -> PipelineResult:
    """Shared `.ido.yml enabled: false` fast exit for both pipelines."""
    review = Review(
        review_job_id=job.id,
        pull_request_id=pull_request.id,
        commit_sha=pull_request.head_sha,
        summary="Review skipped: repository disabled in .ido.yml",
        models={},
        status=ReviewStatus.skipped.value,
    )
    session.add(review)
    job.status = JobStatus.succeeded.value
    job.finished_at = utcnow()
    audit(
        session,
        actor=ACTOR,
        action="repo_disabled",
        entity_type="repository",
        entity_id=repository.id,
        job_id=job.id,
        payload={"review_id": None},
    )
    session.commit()
    return PipelineResult(review_id=review.id)


def run_pipeline(
    session: Session,
    *,
    job: ReviewJob,
    pull_request: PullRequest,
    repository: Repository,
    llm: LLMClient,
    github: GitHubClient | FakeGitHubClient,
    post: bool = True,
    repo_config: RepoConfig | None = None,
    triage_llm: LLMClient | None = None,
    verifier_llm: LLMClient | None = None,
    judge_llm: LLMClient | None = None,
    router: ModelRouter | None = None,
    budget: BudgetGuard | None = None,
) -> PipelineResult:
    """Dispatch by IDO_PIPELINE (settings.pipeline).

    "multi" (default, the spec's multi-agent review: triage -> security /
    logic / quality specialists -> G0 -> G2 verifier -> judge) or "single"
    (one reviewer agent; kept as the A/B baseline for the eval harness).

    `router` maps agents to models (TR-005); without one every agent uses
    `llm` (tests, offline demo). `budget` enforces the cost caps (BR-009).
    """
    if router is None:
        router = ModelRouter.single(llm, triage=triage_llm, verifier=verifier_llm, judge=judge_llm)
    if get_settings().pipeline == "multi":
        from ido.review.multi import run_multi_pipeline

        return run_multi_pipeline(
            session,
            job=job,
            pull_request=pull_request,
            repository=repository,
            llm=llm,
            github=github,
            post=post,
            repo_config=repo_config,
            router=router,
            budget=budget,
        )
    return _run_single(
        session,
        job=job,
        pull_request=pull_request,
        repository=repository,
        llm=llm,
        github=github,
        post=post,
        repo_config=repo_config,
        router=router,
        budget=budget,
    )


def _run_single(
    session: Session,
    *,
    job: ReviewJob,
    pull_request: PullRequest,
    repository: Repository,
    llm: LLMClient,
    github: GitHubClient | FakeGitHubClient,
    post: bool,
    repo_config: RepoConfig | None,
    router: ModelRouter,
    budget: BudgetGuard | None,
) -> PipelineResult:
    from ido.review.degrade import (
        contract_loss_note,
        empty_agent_result,
        llm_skip_reason,
        record_stop,
        stop_note,
        usage_with_budget,
    )

    started = time.monotonic()
    settings = get_settings()
    cfg = repo_config or RepoConfig()
    result = PipelineResult()
    repo_full_name = repository.full_name
    # the pipeline's own deadline, well inside the RQ job timeout (the proof
    # stage skips test runs that would not finish before it)
    from ido.review.chunked import _clock

    deadline = _clock() + settings.review_deadline_seconds()

    def time_left() -> float:
        return deadline - _clock()

    # -- kill switch: .ido.yml enabled: false -------------------------------
    if not cfg.enabled:
        review = Review(
            review_job_id=job.id,
            pull_request_id=pull_request.id,
            commit_sha=pull_request.head_sha,
            summary="Review skipped: repository disabled in .ido.yml",
            models={},
            status=ReviewStatus.skipped.value,
        )
        session.add(review)
        job.status = JobStatus.succeeded.value
        job.finished_at = utcnow()
        audit(
            session,
            actor=ACTOR,
            action="repo_disabled",
            entity_type="repository",
            entity_id=repository.id,
            job_id=job.id,
            payload={"review_id": None},
        )
        session.commit()
        result.review_id = review.id
        return result

    # -- 4. fetch PR metadata + files --------------------------------------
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
        payload={"head_sha": head_sha, "files": len(files_data)},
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

    # -- injection scan + neutralize (PR prose only; diffs stay intact) -----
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

    # -- context build (budget, repo-config paths, untrusted wrapping) ------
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
            **({"mcp": mcp_info} if mcp_info is not None else {}),
        },
    )
    session.commit()

    # -- static analysis (Semgrep/CodeQL; never fails the review) ----------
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

    # -- 5. ReviewerAgent v1 ------------------------------------------------
    # Static analysis only (spec overflow rule, TEST-010, cost caps): the
    # agent is skipped or stopped, the static findings are still posted and
    # the summary says why.
    degraded_note = llm_skip_reason(
        session,
        job_id=job.id,
        files=files,
        path_allowed=cfg.path_allowed,
        static_only=settings.static_only,
        max_lines=settings.full_review_max_lines,
        max_files=settings.full_review_max_files,
    )
    # repository context beyond the diff (review/repo_context.py): only when
    # the reviewer will really run, so a static-only review costs no calls
    from ido.review.repo_context import attach_repo_context, extra_cost

    repo_ctx_meta: dict = {"enabled": False, "reason": "static only"}
    if not degraded_note:
        repo_ctx_meta = attach_repo_context(
            ctx, github, repo_full_name, head_sha, cfg=cfg, pr_paths=pr_paths
        )
    if degraded_note:
        agent = empty_agent_result("static only")
    else:
        try:
            if budget is not None:
                budget.preflight()
            agent = run_reviewer(router.for_role("reviewer"), ctx)
        except (BudgetExceeded, LLMError) as exc:
            agent = empty_agent_result("budget" if isinstance(exc, BudgetExceeded) else "LLM down")
            degraded_note = stop_note(exc, stage="reviewer")
            record_stop(session, job_id=job.id, exc=exc, stage="reviewer")
        else:
            # salvage dropped items or kept nothing: incomplete, never "found nothing"
            degraded_note = contract_loss_note([agent.usage])
    if budget is not None:
        budget.flush(session)
    drafts = agent.output.findings
    audit(
        session,
        actor=ACTOR,
        action="review_produced",
        entity_type="review_job",
        entity_id=job.id,
        job_id=job.id,
        payload={
            "drafts": len(drafts),
            "prompt_version": agent.prompt_version,
            "usage": agent.usage.cost_dict(),
            "injection_flag": agent.output.injection_flag,
            "repo_context": repo_ctx_meta,
        },
    )
    session.commit()

    # -- 6. gate G0 (+ repo-config severity threshold) -----------------------
    max_inline = (
        cfg.max_inline_comments
        if cfg.max_inline_comments is not None
        else settings.review_max_inline_comments
    )
    gate = run_gate(
        drafts,
        ctx.included,
        min_confidence=settings.min_confidence_for("single"),
        max_inline_comments=max_inline,
        require_evidence=settings.review_require_evidence,
        extra_evidence=evidence_text(ctx.surrounding),
        policy=settings.gate_policy,
    )
    # static/LLM fusion: static findings are authoritative; matching LLM
    # findings fold into them (one comment, both sources credited)
    fusion = fuse(gate, static_report, static_files, agent_of=lambda _g: "Reviewer agent")
    # money-guard candidates (lower-confidence rules) need the G2 verifier,
    # which this pipeline does not run: stored unposted, never trusted
    fusion.candidates = unverified_candidates(static_report, static_files)
    gate.gated.extend(fusion.candidates)
    # .ido.yml skip_categories: stored with a visible check, never posted
    from ido.verify.repo_filters import apply_category_filter, categories_off_note

    apply_category_filter(
        session, cfg=cfg, job_id=job.id, findings=list(gate.postable) + list(fusion.static)
    )
    # incremental re-review: hunks outside this push were read-only context
    from ido.review.incremental import apply_incremental_scope

    apply_incremental_scope(plan, list(gate.postable) + list(fusion.static))
    # learnings v0 (same rule as the multi pipeline): a claim this repo already
    # rejected, or a human dismissed, is not posted again
    if settings.learnings_enabled:
        from ido.verify.learnings import apply_suppressions

        apply_suppressions(
            session,
            repository_id=repository.id,
            job_id=job.id,
            findings=list(gate.postable) + list(fusion.static),
        )
    # a finding already posted on an earlier commit of this PR and still open
    # is not posted again (listed in the summary instead)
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
    post_order = fusion.attach(gate, max_inline=max_inline)
    severity_filtered = [g for g in gate.postable if not cfg.severity_allowed(g.draft.severity)]
    postable = [g for g in post_order if cfg.severity_allowed(g.draft.severity)]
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
            "severity_filtered": len(severity_filtered),
            "severity_threshold": cfg.severity_threshold,
            "static_fusion": fusion.audit_payload(),
        },
    )
    audit(
        session,
        actor=ACTOR,
        action="review_planned",
        entity_type="review_job",
        entity_id=job.id,
        job_id=job.id,
        payload={"pipeline": "single", "post": [g.external_key for g in postable[:max_inline]]},
    )
    session.commit()

    # -- 7. store review + findings + gate_checks ---------------------------
    review = Review(
        review_job_id=job.id,
        pull_request_id=pull_request.id,
        commit_sha=head_sha,
        summary="",
        models={
            "pipeline": "single",
            "reviewer": {"prompt_version": agent.prompt_version, "usage": agent.usage.cost_dict()},
            "routing": {"reviewer": router.model_of("reviewer")},
            "budget": budget.summary() if budget is not None else None,
            "incremental": {
                **plan.meta(
                    reviewed_sha=head_sha, cost_usd=budget.run_usd if budget is not None else 0.0
                ),
                # files cut by the review budget were not read: not a full baseline
                "truncated": ctx.truncated,
            },
            "degraded": (
                ("partial" if degraded_note.startswith("Partial") else "static_only")
                if degraded_note
                else None
            ),
            "repo_context": {
                **repo_ctx_meta,
                **extra_cost(int(repo_ctx_meta.get("tokens") or 0), [agent.usage]),
            },
        },
        status=ReviewStatus.draft.value,
    )
    session.add(review)
    session.flush()  # need review.id for findings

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
            evidence={"quotes": g.draft.evidence},
            suggested_fix=g.draft.suggested_fix,
            confidence=g.draft.confidence,
            gate_status=GateStatus.passed.value if g.passed else GateStatus.rejected.value,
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
        if any(g is x for x in severity_filtered):
            g.gate_status = "rejected"
            g.rejection_reason = f"below repo severity threshold ({cfg.severity_threshold})"
            finding.gate_status = GateStatus.rejected.value
            finding.gate_reason = {"rejection": g.rejection_reason}
            _record_check(session, finding, "repo_severity_threshold", CheckResult.fail)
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
    result.rejected_findings = len(gate.rejected) + len(severity_filtered) - len(repeats)

    # -- proof: a failing test for each serious finding to post (ido.proof) --
    # A posting review never waits on a proof: the comment goes out first and
    # the proofs run after it as their own queued job (ido.proof.jobs), which
    # edits each comment when its proof finishes. A review that posts nothing
    # (review-local, the bench) has no comment to wait on: proofs run here.
    from ido.proof.jobs import pending_count, schedule_proofs
    from ido.proof.stage import run_proof_stage

    base_sha_for_proof = pr_data.get("base", {}).get("sha") or pull_request.base_sha or ""
    proofs_pending = pending_count(settings, cfg, postable[:max_inline]) if post else 0
    if not post:
        proof_meta = run_proof_stage(
            session,
            job_id=job.id,
            repo_full_name=repo_full_name,
            github=github,
            head_sha=head_sha,
            base_sha=base_sha_for_proof,
            findings=postable[:max_inline],
            rows=rows,
            client=router.for_role("proof"),
            cfg=cfg,
            settings=settings,
            time_left=time_left,
        )
        if proof_meta.get("enabled"):
            review.models = {**review.models, "proof": proof_meta}
    if budget is not None:
        budget.flush(session)
    session.commit()

    def build_inline(items: list[GatedFinding]) -> list[InlineComment]:
        return [
            (
                g.draft.file_path,
                g.draft.line_start,
                format_inline_comment(g, cfg.teaching),
                g.external_key,
            )
            for g in items[:max_inline]
        ]

    # -- 8. post (idempotent; skippable for review-local) -------------------
    def compose_summary(postable_now: list[GatedFinding]) -> str:
        return teaching.finish_summary(cfg, _summary(postable_now), postable_now)

    def receipt(postable_now: list[GatedFinding]) -> Receipt:
        return Receipt(
            findings=len(postable_now),
            cost_usd=budget.summary()["cost_usd"] if budget is not None else agent.usage.cost_usd,
            model=agent.usage.model or "n/a",
            seconds=time.monotonic() - started,
        )

    def _summary(postable_now: list[GatedFinding]) -> str:
        return format_summary(
            receipt=receipt(postable_now),
            repo_full_name=repo_full_name,
            head_sha=head_sha,
            categories_off_note=categories_off_note(cfg),
            postable=postable_now,
            rejected_count=result.rejected_findings,
            truncated=ctx.truncated,
            skipped=ctx.skipped,
            # The PR note claims instruction-like text was found in the PR title/description, so it
            # is shown only when the deterministic scan of that text found it. A model's own
            # injection_flag is kept in the agent output and audit trail, not posted: on 13 Nov a
            # clean PR got the note because an agent flagged ordinary code.
            injection_flag=scan.detected,
            model_summary=teaching.model_text(cfg, agent.output.summary),
            prompt_version=agent.prompt_version,
            model_id=agent.usage.model,
            degraded_note=degraded_note,
            static_line=static_report.summary_line(),
            money_line=static_report.money_line(verifier=False),
            still_open=merge_still_open(still_open_lines(repeats), plan.carried),
            scope_note=plan.note,
            proofs_pending=proofs_pending,
        )

    if not post:
        summary = compose_summary(postable)
        review.summary = summary
        job.usage = usage_with_budget(agent.usage.cost_dict(), budget)
        audit(
            session,
            actor=ACTOR,
            action="review_stored",
            entity_type="review",
            entity_id=review.id,
            job_id=job.id,
            payload={"posted": False, "mode": "local"},
        )
        session.commit()
        result.summary = summary
        result.usage = usage_with_budget(agent.usage.cost_dict(), budget)
        return result

    # G1: re-check the PR head right before posting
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
        reanchor_outcome = reanchor(postable, fresh_files, current_head_sha=head_now)
        _apply_reanchor(session, job, rows, reanchor_outcome, head_now, action="finding")
        postable = reanchor_outcome.kept + reanchor_outcome.reanchored
        head_sha = head_now
        review.commit_sha = head_sha
        pull_request.head_sha = head_sha
        job.commit_sha = head_sha
        session.commit()

    summary = compose_summary(postable)
    review.summary = summary
    job.usage = usage_with_budget(agent.usage.cost_dict(), budget)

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
        result.usage = usage_with_budget(agent.usage.cost_dict(), budget)
        return result

    posted_inline = build_inline(postable)
    outcome = None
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
            # Stale position despite G1: re-anchor once from the freshest files,
            # retry once, then degrade gracefully (review failed, no crash).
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
            reanchor_422 = reanchor(postable, fresh_files, current_head_sha=head_sha)
            _apply_reanchor(session, job, rows, reanchor_422, head_sha, action="finding_422")
            postable = reanchor_422.kept + reanchor_422.reanchored
            summary = compose_summary(postable)
            review.summary = summary
            posted_inline = build_inline(postable)
            session.commit()
            outcome = post_review(  # one retry; a second 422 propagates to job failure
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
            postable=postable,
            receipt=lambda: receipt(postable),
            enabled=settings.check_run_enabled,
            fail_on=settings.check_run_fail_on,
            incomplete=bool(degraded_note) and not settings.static_only,
            incomplete_conclusion=settings.check_incomplete_conclusion,
            review=review,
        )
    else:
        review.status = ReviewStatus.failed.value
    job.usage = usage_with_budget(agent.usage.cost_dict(), budget)
    job.status = JobStatus.succeeded.value
    session.commit()

    if outcome.posted:
        # proofs run after the comment, as their own job (never delays it)
        schedule_proofs(
            session,
            review=review,
            job_id=job.id,
            findings=postable[:max_inline],
            cfg=cfg,
            settings=settings,
            head_sha=head_sha,
            base_sha=base_sha_for_proof,
        )

    result.posted = outcome.posted
    result.posted_inline = len(posted_inline)
    result.usage = usage_with_budget(agent.usage.cost_dict(), budget)
    result.summary = summary
    return result


def mark_job(session: Session, job: ReviewJob, status: JobStatus, error: str | None = None) -> None:
    job.status = status.value
    job.error = error
    job.finished_at = utcnow()

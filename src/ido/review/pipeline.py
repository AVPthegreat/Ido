"""The review pipeline: fetch → context → reviewer → gate → store → post.

One function, the exact chain from plan Section 3 (steps 4–8). The webhook
endpoint owns steps 1–3. Every step commits its audit event when it commits
its work, so the trail shows progress even when a later step fails.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import get_settings
from ido.db.models import (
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
from ido.github.client import GitHubClient
from ido.github.fake import FakeGitHubClient
from ido.llm.client import LLMClient
from ido.review.agents import run_reviewer
from ido.review.context import build_context, scan_injection_hints
from ido.review.diffmodel import parse_files
from ido.review.poster import format_inline_comment, format_summary, post_review
from ido.verify.gate import run_gate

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


def run_pipeline(
    session: Session,
    *,
    job: ReviewJob,
    pull_request: PullRequest,
    repository: Repository,
    llm: LLMClient,
    github: GitHubClient | FakeGitHubClient,
    post: bool = True,
) -> PipelineResult:
    settings = get_settings()
    result = PipelineResult()
    repo_full_name = repository.full_name

    # -- 4. fetch PR metadata + files --------------------------------------
    pr_data = github.get_pull(repo_full_name, pull_request.number)
    files_data = github.get_pull_files(repo_full_name, pull_request.number)
    head_sha: str = pr_data.get("head", {}).get("sha", pull_request.head_sha)
    title: str = pr_data.get("title", pull_request.title)
    description: str = pr_data.get("body") or ""

    pull_request.head_sha = head_sha
    pull_request.title = title
    job.commit_sha = head_sha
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

    # -- context build (budget, untrusted wrapping, cheap injection scan) --
    files = parse_files(files_data)
    ctx = build_context(
        repo_full_name=repo_full_name,
        pr_number=pull_request.number,
        title=title,
        description=description,
        head_sha=head_sha,
        files=files,
        max_files=settings.max_files,
        max_changed_lines=settings.max_changed_lines,
    )
    hints = scan_injection_hints(title + "\n" + description)
    if hints:
        audit(
            session,
            actor=ACTOR,
            action="injection_detected",
            entity_type="pull_request",
            entity_id=pull_request.id,
            job_id=job.id,
            payload={"matches": hints[:10], "scanned": "title+description"},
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
        },
    )
    session.commit()

    # -- 5. ReviewerAgent v1 ------------------------------------------------
    agent = run_reviewer(llm, ctx)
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
        },
    )
    session.commit()

    # -- 6. gate G0 ---------------------------------------------------------
    gate = run_gate(
        drafts,
        ctx.included,
        min_confidence=settings.review_min_confidence,
        max_inline_comments=settings.review_max_inline_comments,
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

    # -- 7. store review + findings + gate_checks ---------------------------
    review = Review(
        review_job_id=job.id,
        pull_request_id=pull_request.id,
        commit_sha=head_sha,
        summary="",
        models={
            "reviewer": {"prompt_version": agent.prompt_version, "usage": agent.usage.cost_dict()}
        },
        status=ReviewStatus.draft.value,
    )
    session.add(review)
    session.flush()  # need review.id for findings

    posted_inline: list[InlineComment] = []
    for g in gate.postable[: settings.review_max_inline_comments]:
        posted_inline.append(
            (g.draft.file_path, g.draft.line_start, format_inline_comment(g), g.external_key)
        )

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
        for c in g.checks:
            session.add(
                GateCheck(
                    finding_id=finding.id,
                    check_name=c.check_name,
                    result=c.result.value,
                    detail=c.detail,
                )
            )
    session.commit()
    result.review_id = review.id
    result.stored_findings = len(gate.gated)
    result.rejected_findings = len(gate.rejected)

    # -- 8. post (idempotent; skippable for review-local) -------------------
    summary = format_summary(
        postable=gate.postable,
        rejected_count=len(gate.rejected),
        truncated=ctx.truncated,
        skipped=ctx.skipped,
        injection_flag=agent.output.injection_flag,
        model_summary=agent.output.summary,
        prompt_version=agent.prompt_version,
        model_id=agent.usage.model,
    )
    review.summary = summary
    result.summary = summary
    job.usage = agent.usage.cost_dict()
    result.usage = agent.usage.cost_dict()

    if not post:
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
        return result

    already = session.scalar(
        select(Review).where(
            Review.pull_request_id == pull_request.id,
            Review.commit_sha == head_sha,
            Review.status == ReviewStatus.posted.value,
        )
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
        return result

    outcome = post_review(
        github,
        repo_full_name=repo_full_name,
        pr_number=pull_request.number,
        summary=summary,
        inline=[(p, ln, body) for p, ln, body, _ in posted_inline],
    )
    if outcome.posted:
        review.status = ReviewStatus.posted.value
        review.comment_id = outcome.review_id
        keys_posted = {k for _, _, _, k in posted_inline}
        for f in session.scalars(select(Finding).where(Finding.review_id == review.id)):
            if f.external_key in keys_posted:
                f.comment_id = outcome.review_id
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
    else:
        review.status = ReviewStatus.failed.value
    job.usage = agent.usage.cost_dict()
    job.status = JobStatus.succeeded.value
    session.commit()

    result.posted = outcome.posted
    result.posted_inline = len(posted_inline)
    result.usage = agent.usage.cost_dict()
    result.summary = summary
    return result


def mark_job(session: Session, job: ReviewJob, status: JobStatus, error: str | None = None) -> None:
    job.status = status.value
    job.error = error
    job.finished_at = utcnow()

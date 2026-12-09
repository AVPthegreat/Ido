"""Read-side builders for /api/v1: rows -> wire models, in batched queries.

Every list builder loads its related rows with one `IN (...)` query per kind
(jobs, reviews, findings, gate checks, states, resolutions), never one query
per row, so a page of 100 PRs costs a constant number of round trips.
"""

from __future__ import annotations

import math
import re
import uuid
from collections import defaultdict
from collections.abc import Iterable, Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import Select, func, select
from sqlalchemy.orm import Session

from ido.api.v1.schemas import (
    AuditContext,
    AuditEventOut,
    Evidence,
    FindingCounts,
    FindingOut,
    GateCheckOut,
    InstallationOut,
    JobOut,
    Pagination,
    ProofOut,
    ProofRunnerOut,
    Provenance,
    PullRequestOut,
    RepoRef,
    RepositoryOut,
    ResolutionOut,
    ReviewBrief,
    ReviewMode,
    ReviewOut,
)
from ido.db.models import (
    AuditEvent,
    Finding,
    FixRequest,
    GateCheck,
    Installation,
    LlmSpend,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
)
from ido.db.models_human import FindingState, FindingStatus, Resolution
from ido.teaching.review import visible_suggested_fix

STATIC_TOOLS = {"semgrep", "codeql", "moneyguard"}

# The spec's three agent types; Ido's specialists map onto them.
AGENT_TYPE_BY_CATEGORY = {
    "security": "security",
    "correctness": "logic",
    "concurrency": "logic",
    "contract": "logic",
    "performance": "quality",  # same mapping as ido.llm.router.SPECIALIST_AGENT
    "tests": "quality",
    "style": "quality",
}

_AGGREGATING_ACTIONS = {
    "gate_completed",
    "learnings_suppressed",
    "learning_recorded",
    "verifier_completed",
    "g3_corroborated",
    "judge_completed",
    "review_produced",
    "review_stored",
    "review_planned",
}


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    text = value.isoformat()
    return text if value.tzinfo is not None else f"{text}Z"


def paginate(total: int, page: int, per_page: int) -> Pagination:
    return Pagination(
        page=page,
        per_page=per_page,
        total=total,
        total_pages=max(1, math.ceil(total / per_page)) if per_page else 1,
    )


def count_of(session: Session, query: Select[Any]) -> int:
    return int(session.scalar(select(func.count()).select_from(query.subquery())) or 0)


# --- installations / repositories ---------------------------------------------


def installation_out(inst: Installation) -> InstallationOut:
    status = getattr(inst, "status", None) or "active"
    last = getattr(inst, "last_event_at", None)
    return InstallationOut(
        id=inst.id,
        github_installation_id=inst.installation_id,
        account=inst.account_login,
        account_type=inst.account_type,
        status=status,
        last_event_at=iso(last),
        last_event=getattr(inst, "last_event", None),
        webhook_active=status == "active" and last is not None,
    )


def repositories_out(
    session: Session, repos: Sequence[Repository], pr_scope: Any = None
) -> list[RepositoryOut]:
    """`pr_scope`: optional SQL condition on PullRequest (a `student` key counts only the pull
    requests they authored in their own-only repositories, never class-wide totals)."""
    if not repos:
        return []
    ids = [r.id for r in repos]
    scope = [pr_scope] if pr_scope is not None else []
    installations = {
        i.id: i
        for i in session.scalars(
            select(Installation).where(Installation.id.in_({r.installation_id for r in repos}))
        )
    }
    pr_counts = dict(
        session.execute(
            select(PullRequest.repository_id, func.count())
            .where(PullRequest.repository_id.in_(ids), *scope)
            .group_by(PullRequest.repository_id)
        ).all()
    )
    last_activity = dict(
        session.execute(
            select(PullRequest.repository_id, func.max(PullRequest.updated_at))
            .where(PullRequest.repository_id.in_(ids), *scope)
            .group_by(PullRequest.repository_id)
        ).all()
    )
    open_by_sev = open_findings_by_repo_severity(session, ids, pr_scope)
    review_stats = {
        int(repo): (int(n), last)
        for repo, n, last in session.execute(
            select(PullRequest.repository_id, func.count(Review.id), func.max(Review.created_at))
            .join(Review, Review.pull_request_id == PullRequest.id)
            .where(PullRequest.repository_id.in_(ids), *scope)
            .group_by(PullRequest.repository_id)
        ).all()
    }
    finding_totals = dict(
        session.execute(
            select(PullRequest.repository_id, func.count(Finding.id))
            .join(Review, Review.pull_request_id == PullRequest.id)
            .join(Finding, Finding.review_id == Review.id)
            .where(PullRequest.repository_id.in_(ids), Finding.gate_status != "rejected", *scope)
            .group_by(PullRequest.repository_id)
        ).all()
    )
    out = []
    for r in repos:
        inst = installations.get(r.installation_id)
        if inst is None:  # pragma: no cover - FK guarantees it
            continue
        out.append(
            RepositoryOut(
                id=r.id,
                github_repo_id=r.github_repo_id,
                full_name=r.full_name,
                default_branch=r.default_branch,
                active=r.is_active,
                demo=bool((r.config or {}).get("demo")),
                installation=installation_out(inst),
                pull_request_count=int(pr_counts.get(r.id, 0)),
                open_finding_count=sum(open_by_sev.get(r.id, {}).values()),
                last_activity_at=iso(last_activity.get(r.id)),
                review_count=review_stats.get(r.id, (0, None))[0],
                finding_count=int(finding_totals.get(r.id, 0)),
                last_review_at=iso(review_stats.get(r.id, (0, None))[1]),
                open_by_severity=dict(open_by_sev.get(r.id, {})),
            )
        )
    return out


def latest_review_ids(session: Session, pr_ids: Iterable[int]) -> dict[int, int]:
    """PR id -> id of its newest review (highest id)."""
    pr_ids = list(pr_ids)
    if not pr_ids:
        return {}
    rows = session.execute(
        select(Review.pull_request_id, func.max(Review.id))
        .where(Review.pull_request_id.in_(pr_ids))
        .group_by(Review.pull_request_id)
    ).all()
    return {int(pr): int(rid) for pr, rid in rows}


def open_findings_by_repo_severity(
    session: Session, repo_ids: list[int], pr_scope: Any = None
) -> dict[int, dict[str, int]]:
    """repository id -> severity -> open gate-passed findings in each PR's latest review."""
    out: dict[int, dict[str, int]] = defaultdict(dict)
    if not repo_ids:
        return out
    latest = (
        select(Review.pull_request_id, func.max(Review.id).label("rid"))
        .join(PullRequest, PullRequest.id == Review.pull_request_id)
        .where(PullRequest.repository_id.in_(repo_ids))
        .group_by(Review.pull_request_id)
        .subquery()
    )
    for repo_id, sev, n in session.execute(
        select(PullRequest.repository_id, Finding.severity, func.count(Finding.id))
        .join(latest, latest.c.rid == Finding.review_id)
        .join(PullRequest, PullRequest.id == latest.c.pull_request_id)
        .outerjoin(FindingState, FindingState.finding_id == Finding.id)
        .where(
            PullRequest.repository_id.in_(repo_ids),
            Finding.gate_status != "rejected",
            (FindingState.status.is_(None)) | (FindingState.status == FindingStatus.open.value),
            *([pr_scope] if pr_scope is not None else []),
        )
        .group_by(PullRequest.repository_id, Finding.severity)
    ).all():
        out[int(repo_id)][str(sev)] = int(n)
    return out


# --- jobs / reviews / pull requests ---------------------------------------------


def job_out(job: ReviewJob, *, admin: bool = False) -> JobOut:
    """``admin``: the caller is a REPO_ADMIN. Everyone else gets the failure
    CATEGORY (``public_failure_reason``), never the raw error: its first line can
    name internal hosts, ports and DB users (BREAK_REPORT open item)."""
    duration = None
    if job.started_at and job.finished_at:
        duration = round((job.finished_at - job.started_at).total_seconds(), 3)
    error: str | None = None
    if job.error and admin:
        error = (job.error.strip().splitlines() or [""])[0][:300]
    elif job.error:
        from ido.review.jobs import public_failure_reason

        error = public_failure_reason(job.error)
    return JobOut(
        id=str(job.id),
        pull_request_id=job.pull_request_id,
        status=job.status,
        trigger=job.trigger,
        attempt=job.attempt,
        commit_sha=job.commit_sha,
        error=error,
        enqueued_at=iso(job.enqueued_at),
        started_at=iso(job.started_at),
        finished_at=iso(job.finished_at),
        duration_seconds=duration,
    )


def review_out(review: Review, mode: tuple[ReviewMode, str | None] | None = None) -> ReviewOut:
    return ReviewOut(
        id=review.id,
        commit_sha=review.commit_sha,
        status=review.status,
        pipeline=str((review.models or {}).get("pipeline", "single")),
        summary=review.summary,
        comment_id=review.comment_id,
        created_at=iso(review.created_at),
        mode=mode[0] if mode else None,
        mode_reason=mode[1] if mode else None,
    )


# --- review mode: how a review actually ran -------------------------------------------

# Audit actions written by ido.review.degrade when the AI agents did not run.
MODE_ACTIONS = ("budget_exceeded", "diff_oversized", "static_only_mode", "llm_unavailable")
_CHUNK = 500  # IN (...) lists stay well under sqlite's bound-parameter limit

_CAP_REASON = {
    "per_installation_day_usd": "Today's AI cost cap for this installation",
    "per_day_usd": "Today's AI cost cap",
    "per_month_usd": "This month's AI cost cap",
    "per_review_usd": "The AI cost cap for one review",
    "per_review_tokens": "The token cap for one review",
}
_SKIP_REASON = {
    "unchanged": "This commit was already reviewed, so there was nothing new to review.",
    "nothing_new": "Nothing new to review on this push.",
    "forced_recent": "This commit had a forced review moments earlier, so it was not repeated.",
    "limit_hourly": "Re-reviews of this pull request were paused: too many pushes in the "
    "last hour.",
    "limit_budget": "Re-reviews of this pull request were paused: its AI cost limit was reached.",
}


def chunks(items: Sequence[Any], size: int = _CHUNK) -> Iterable[Sequence[Any]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def mode_events(
    session: Session, job_ids: Iterable[uuid.UUID]
) -> dict[uuid.UUID, dict[str, dict[str, Any]]]:
    """job id -> {degrade audit action -> its payload}, for a whole page of jobs at once."""
    ids = list({j for j in job_ids if j is not None})
    out: dict[uuid.UUID, dict[str, dict[str, Any]]] = defaultdict(dict)
    for part in chunks(ids):
        for job_id, action, payload in session.execute(
            select(AuditEvent.job_id, AuditEvent.action, AuditEvent.payload)
            .where(AuditEvent.job_id.in_(part), AuditEvent.action.in_(MODE_ACTIONS))
            .order_by(AuditEvent.id)
        ).all():
            out[job_id].setdefault(action, payload if isinstance(payload, dict) else {})
    return out


def _n(value: Any) -> str:
    try:
        return f"{int(value):,}"
    except (TypeError, ValueError):
        return "?"


def _money(value: Any) -> str | None:
    try:
        return f"${float(value):,.2f}"
    except (TypeError, ValueError):
        return None


def _budget_reason(exceeded: dict[str, Any], caps: dict[str, Any]) -> str:
    cap = str(exceeded.get("cap") or "")
    what = _CAP_REASON.get(cap, "An AI cost cap")
    limit: str | None = None
    if cap == "per_review_tokens":
        limit = f"{_n(caps.get(cap))} tokens" if caps.get(cap) is not None else None
    elif caps.get(cap) is not None:
        limit = _money(caps.get(cap))
    if limit is None:
        found = re.search(r"cap \$?([0-9][0-9,.]*)", str(exceeded.get("detail") or ""))
        if found:
            limit = ("$" if cap != "per_review_tokens" else "") + found.group(1)
    suffix = f" ({limit})" if limit else ""
    return f"{what}{suffix} was reached, so only the free static tools ran."


def review_mode(
    review: Review, job_audit_actions: dict[str, dict[str, Any]] | None = None
) -> tuple[ReviewMode, str | None]:
    """(mode, reason) for one review. `job_audit_actions`: the review's job's degrade audit
    events (action -> payload), from `mode_events`. The reason is None for "ai"."""
    events = job_audit_actions or {}
    models: dict[str, Any] = review.models if isinstance(review.models, dict) else {}
    inc: dict[str, Any] = (
        models["incremental"] if isinstance(models.get("incremental"), dict) else {}
    )
    if review.status == "skipped" or inc.get("mode") == "skip":
        return "skipped", _SKIP_REASON.get(
            str(inc.get("skip") or ""), "Nothing new to review on this push."
        )
    degraded = models.get("degraded")
    static_only = degraded == "static_only" or (
        "degraded" not in models and ("static_only_mode" in events or "diff_oversized" in events)
    )
    if not static_only:
        return "ai", None
    budget: dict[str, Any] = models["budget"] if isinstance(models.get("budget"), dict) else {}
    exceeded = budget.get("exceeded") if isinstance(budget.get("exceeded"), dict) else None
    if "static_only_mode" in events:
        return "static_only_config", "This server runs in static-analysis-only mode."
    if "diff_oversized" in events:
        p = events["diff_oversized"]
        return "static_only_oversized", (
            f"The change was too large for an AI review ({_n(p.get('changed_lines'))} changed "
            f"lines in {_n(p.get('files'))} files; the limit is {_n(p.get('max_lines'))} lines "
            f"or {_n(p.get('max_files'))} files), so only the static tools ran."
        )
    if exceeded is None and "budget_exceeded" in events:
        exceeded = events["budget_exceeded"]
    if exceeded:
        caps: dict[str, Any] = budget["caps"] if isinstance(budget.get("caps"), dict) else {}
        return "static_only_budget", _budget_reason(exceeded, caps)
    if "llm_unavailable" in events:
        return (
            "static_only_llm_error",
            "The AI model could not be reached, so only the static tools ran.",
        )
    return "static_only", "Only the static analysis tools ran on this review."


def review_modes(
    session: Session, reviews: Sequence[Review]
) -> dict[int, tuple[ReviewMode, str | None]]:
    """review id -> (mode, reason), with one audit query per 500 reviews."""
    events = mode_events(session, [r.review_job_id for r in reviews])
    return {r.id: review_mode(r, events.get(r.review_job_id)) for r in reviews}


def mode_counts(modes: Iterable[str]) -> dict[str, int]:
    """ReviewModeCounts from a list of modes."""
    out = {
        "total": 0,
        "ai": 0,
        "static_only_budget": 0,
        "static_only_oversized": 0,
        "static_only_other": 0,
        "skipped": 0,
    }
    for m in modes:
        out["total"] += 1
        key = m if m in out and m != "total" else "static_only_other"
        out[key] += 1
    return out


def is_static_only(mode: str) -> bool:
    return mode.startswith("static_only")


def _latest_jobs(session: Session, pr_ids: list[int]) -> dict[int, ReviewJob]:
    if not pr_ids:
        return {}
    latest: dict[int, ReviewJob] = {}
    jobs = session.scalars(
        select(ReviewJob)
        .where(ReviewJob.pull_request_id.in_(pr_ids))
        .order_by(ReviewJob.enqueued_at.desc(), ReviewJob.id.desc())
    )
    for job in jobs:
        latest.setdefault(job.pull_request_id, job)
    return latest


def _running_stage(session: Session, job: ReviewJob) -> str:
    actions = session.scalars(
        select(AuditEvent.action)
        .where(AuditEvent.job_id == job.id)
        .order_by(AuditEvent.id.desc())
        .limit(1)
    ).all()
    last = actions[0] if actions else ""
    if last == "review_posted":
        return "COMMENTS_POSTED"
    if last in _AGGREGATING_ACTIONS:
        return "AGGREGATING"
    if "static" in last:
        return "STATIC_ANALYSIS_RUNNING"
    return "AGENT_REVIEW_RUNNING"


def review_state(session: Session, job: ReviewJob | None, counts: FindingCounts) -> str:
    """Map job + human progress onto the spec's Product States."""
    if job is None:
        return "PR_OPENED"
    if job.status == "queued":
        return "QUEUED"
    if job.status == "running":
        return _running_stage(session, job)
    if job.status in ("failed", "dead"):
        return "ANALYSIS_FAILED"
    closed = counts.resolved + counts.dismissed + counts.false_positive
    if counts.total and closed == counts.total:
        return "RESOLVED"
    if closed:
        return "UNDER_HUMAN_REVIEW"
    return "COMMENTS_POSTED"


def _states_for(session: Session, finding_ids: list[int]) -> dict[int, FindingState]:
    if not finding_ids:
        return {}
    return {
        s.finding_id: s
        for s in session.scalars(
            select(FindingState).where(FindingState.finding_id.in_(finding_ids))
        )
    }


def finding_counts(findings: Sequence[Finding], states: dict[int, str]) -> FindingCounts:
    """Counts by human status/severity/category/source. `states`: finding id -> status."""
    counts = FindingCounts()
    sev: dict[str, int] = defaultdict(int)
    cat: dict[str, int] = defaultdict(int)
    src: dict[str, int] = defaultdict(int)
    for f in findings:
        counts.total += 1
        status = states.get(f.id, FindingStatus.open.value)
        if status == FindingStatus.open.value:
            counts.open += 1
        elif status == FindingStatus.resolved.value:
            counts.resolved += 1
        elif status == FindingStatus.dismissed.value:
            counts.dismissed += 1
        elif status == FindingStatus.false_positive.value:
            counts.false_positive += 1
        sev[f.severity] += 1
        cat[f.category] += 1
        src["tool" if _tool_name(f) else "agent"] += 1
    counts.by_severity = dict(sev)
    counts.by_category = dict(cat)
    counts.by_source = dict(src)
    return counts


def pull_requests_out(
    session: Session,
    prs: Sequence[PullRequest],
    repos: dict[int, Repository],
    *,
    admin: bool = False,
) -> list[PullRequestOut]:
    pr_ids = [p.id for p in prs]
    jobs = _latest_jobs(session, pr_ids)
    latest = latest_review_ids(session, pr_ids)
    findings_by_review: dict[int, list[Finding]] = defaultdict(list)
    if latest:
        for f in session.scalars(
            select(Finding).where(
                Finding.review_id.in_(latest.values()), Finding.gate_status != "rejected"
            )
        ):
            findings_by_review[f.review_id].append(f)
    all_ids = [f.id for fs in findings_by_review.values() for f in fs]
    states = {fid: st.status for fid, st in _states_for(session, all_ids).items()}
    review_stats: dict[int, tuple[int, Any, Any]] = {}
    first_job: dict[int, Any] = {}
    modes: dict[int, tuple[ReviewMode, str | None]] = {}
    if pr_ids:
        review_stats = {
            int(pr): (int(n), first, last)
            for pr, n, first, last in session.execute(
                select(
                    Review.pull_request_id,
                    func.count(Review.id),
                    func.min(Review.created_at),
                    func.max(Review.created_at),
                )
                .where(Review.pull_request_id.in_(pr_ids))
                .group_by(Review.pull_request_id)
            ).all()
        }
        first_job = dict(
            session.execute(
                select(ReviewJob.pull_request_id, func.min(ReviewJob.enqueued_at))
                .where(ReviewJob.pull_request_id.in_(pr_ids))
                .group_by(ReviewJob.pull_request_id)
            ).all()
        )
    if latest:
        modes = review_modes(
            session, list(session.scalars(select(Review).where(Review.id.in_(latest.values()))))
        )
    out = []
    for pr in prs:
        repo = repos[pr.repository_id]
        fs = findings_by_review.get(latest.get(pr.id, -1), [])
        counts = finding_counts(fs, states)
        job = jobs.get(pr.id)
        out.append(
            PullRequestOut(
                id=pr.id,
                number=pr.number,
                title=pr.title or f"Pull request #{pr.number}",
                author=pr.author_login,
                state=pr.state,
                head_sha=pr.head_sha,
                head_ref=pr.head_ref,
                base_ref=pr.base_ref,
                html_url=f"https://github.com/{repo.full_name}/pull/{pr.number}",
                repository=RepoRef(id=repo.id, full_name=repo.full_name),
                opened_at=iso(pr.opened_at),
                updated_at=iso(pr.updated_at),
                review_state=review_state(session, job, counts),  # type: ignore[arg-type]
                latest_job=job_out(job, admin=admin) if job else None,
                finding_counts=counts,
                review_count=review_stats.get(pr.id, (0, None, None))[0],
                first_seen_at=iso(
                    first_job.get(pr.id)
                    or pr.opened_at
                    or review_stats.get(pr.id, (0, None, None))[1]
                ),
                last_review_at=iso(review_stats.get(pr.id, (0, None, None))[2]),
                latest_review_mode=modes[latest[pr.id]][0] if pr.id in latest else None,
            )
        )
    return out


def review_briefs(session: Session, pr_id: int, limit: int = 50) -> list[ReviewBrief]:
    """A PR's reviews, newest first: mode, gate-passed finding counts, cost."""
    reviews = list(
        session.scalars(
            select(Review)
            .where(Review.pull_request_id == pr_id)
            .order_by(Review.id.desc())
            .limit(limit)
        )
    )
    if not reviews:
        return []
    ids = [r.id for r in reviews]
    by_sev: dict[int, dict[str, int]] = defaultdict(dict)
    for rid, sev, n in session.execute(
        select(Finding.review_id, Finding.severity, func.count(Finding.id))
        .where(Finding.review_id.in_(ids), Finding.gate_status != "rejected")
        .group_by(Finding.review_id, Finding.severity)
    ).all():
        by_sev[int(rid)][str(sev)] = int(n)
    costs = dict(
        session.execute(
            select(LlmSpend.review_job_id, func.sum(LlmSpend.cost_usd))
            .where(LlmSpend.review_job_id.in_({r.review_job_id for r in reviews}))
            .group_by(LlmSpend.review_job_id)
        ).all()
    )
    modes = review_modes(session, reviews)
    out = []
    for r in reviews:
        mode, reason = modes[r.id]
        cost = costs.get(r.review_job_id)
        out.append(
            ReviewBrief(
                id=r.id,
                commit_sha=r.commit_sha,
                status=r.status,
                pipeline=str((r.models or {}).get("pipeline", "single")),
                mode=mode,
                mode_reason=reason,
                finding_count=sum(by_sev[r.id].values()),
                by_severity=by_sev[r.id],
                comment_posted=r.comment_id is not None,
                created_at=iso(r.created_at),
                cost_usd=round(float(cost), 6) if cost is not None else None,
            )
        )
    return out


# --- findings -----------------------------------------------------------------------


def _tool_name(f: Finding) -> str | None:
    """Static-tool provenance, if the producing lane recorded one.

    Read defensively so this module works before and after the static-analysis
    lane lands: an explicit `source`/`tool` attribute, or evidence["source"].
    """
    for attr in ("tool", "source"):
        value = getattr(f, attr, None)
        if isinstance(value, str) and value.lower() in STATIC_TOOLS:
            return value.lower()
    ev = f.evidence or {}
    static = _static_meta(ev)
    if static:
        return str(static[0].get("tool") or "static").lower()
    src = ev.get("source") if isinstance(ev, dict) else None
    if isinstance(src, dict):
        name = str(src.get("tool") or src.get("name") or "").lower()
        if name in STATIC_TOOLS or src.get("kind") == "tool":
            return name or "static"
    elif isinstance(src, str) and src.lower() in STATIC_TOOLS:
        return src.lower()
    return None


_TOOL_LABELS = {"semgrep": "Semgrep", "codeql": "CodeQL", "moneyguard": "Ido money guard"}


def _static_meta(ev: Any) -> list[dict[str, Any]]:
    """evidence.provenance.static: what the static lane records on a finding
    it produced (one entry per tool result fused into it)."""
    if not isinstance(ev, dict):
        return []
    prov = ev.get("provenance")
    static = prov.get("static") if isinstance(prov, dict) else None
    return [m for m in static if isinstance(m, dict)] if isinstance(static, list) else []


def _contributors(ev: dict[str, Any]) -> list[str]:
    prov = ev.get("provenance") if isinstance(ev.get("provenance"), dict) else {}
    out: list[str] = []
    for meta in _static_meta(ev):
        tool = str(meta.get("tool") or "")
        detail = ", ".join(
            [str(meta.get("rule_id") or ""), *[str(c) for c in meta.get("cwe", [])[:1]]]
        )
        out.append(f"{_TOOL_LABELS.get(tool, tool)} ({detail})")
    out += [str(a) for a in (prov or {}).get("agents", []) if a]
    return out


def proof_out(f: Finding) -> ProofOut | None:
    """The finding's proof (ido.proof), or None when no proof was attempted."""
    status = f.proof_status
    if status not in ("proven", "not_proven", "error", "skipped"):
        return None
    p = f.proof if isinstance(f.proof, dict) else {}
    runner = p.get("runner") if isinstance(p.get("runner"), dict) else None

    def opt(key: str) -> str | None:
        value = p.get(key)
        return str(value) if value not in (None, "") else None

    return ProofOut(
        status=status,  # type: ignore[arg-type]  # checked against the literal above
        reason=str(p.get("reason", "")),
        language=opt("language"),
        test_file=opt("test_file"),
        test_code=opt("test_code"),
        shareable=p["shareable"] if isinstance(p.get("shareable"), bool) else None,
        vet_reason=opt("vet_reason"),
        grammar_ok=p["grammar_ok"] if isinstance(p.get("grammar_ok"), bool) else None,
        grammar_reason=opt("grammar_reason"),
        command_withheld=opt("command_withheld"),
        command=opt("command"),
        expected_exception=opt("expected_exception"),
        head_sha=opt("head_sha"),
        runner=ProofRunnerOut(
            backend=runner.get("backend"),
            isolation=[str(x) for x in runner.get("isolation") or []],
            returncode=runner.get("returncode"),
            timed_out=bool(runner.get("timed_out")),
            duration_s=runner.get("duration_s"),
            output=str(runner.get("output", "")),
        )
        if runner
        else None,
    )


def provenance(f: Finding, review: Review | None) -> Provenance:
    models: dict[str, Any] = (review.models if review else None) or {}
    pipeline = str(models.get("pipeline") or ("single" if "reviewer" in models else "")) or None
    ev = f.evidence if isinstance(f.evidence, dict) else {}
    raw_src = ev.get("source")
    src: dict[str, Any] = raw_src if isinstance(raw_src, dict) else {}
    tool = _tool_name(f)
    static = _static_meta(ev)
    if tool:
        first = static[0] if static else src
        return Provenance(
            kind="tool",
            name=tool,
            agent_type=None,
            model=None,
            prompt_version=None,
            tool_version=str(first.get("version") or first.get("tool_version") or "") or None,
            rule_id=str(
                getattr(f, "rule_id", None) or first.get("rule_id") or ev.get("rule_id") or ""
            )
            or None,
            pipeline=pipeline,
            cwe=[str(c) for m in static for c in m.get("cwe", [])][:3],
            contributors=_contributors(ev),
        )
    agent_type = AGENT_TYPE_BY_CATEGORY.get(f.category, "logic")
    if pipeline == "multi":
        specialists = models.get("specialists") or {}
        meta = specialists.get(f.category) or {}
        name = f"{f.category}-specialist" if meta else "multi-agent"
    else:
        meta = models.get("reviewer") or {}
        name = "reviewer"
    usage = meta.get("usage") or {}
    return Provenance(
        kind="agent",
        name=str(src.get("agent") or name),
        agent_type=agent_type,  # type: ignore[arg-type]
        model=str(usage.get("model") or "") or None,
        prompt_version=str(meta.get("prompt_version") or "") or None,
        tool_version=None,
        rule_id=None,
        pipeline=pipeline,
        merged_into=str(ev.get("merged_into") or "") or None,
    )


def resolution_out(r: Resolution) -> ResolutionOut:
    return ResolutionOut(
        id=r.id,
        finding_id=r.finding_id,
        resolution=r.resolution,
        previous_status=r.previous_status,
        reason=r.reason,
        resolved_by=r.resolved_by,
        via=r.via,
        created_at=iso(r.created_at),
    )


def findings_out(session: Session, findings: Sequence[Finding]) -> list[FindingOut]:
    if not findings:
        return []
    ids = [f.id for f in findings]
    reviews = {
        r.id: r
        for r in session.scalars(
            select(Review).where(Review.id.in_({f.review_id for f in findings}))
        )
    }
    prs = {
        p.id: p
        for p in session.scalars(
            select(PullRequest).where(
                PullRequest.id.in_({r.pull_request_id for r in reviews.values()})
            )
        )
    }
    repos = {
        r.id: r
        for r in session.scalars(
            select(Repository).where(Repository.id.in_({p.repository_id for p in prs.values()}))
        )
    }
    checks: dict[int, list[GateCheck]] = defaultdict(list)
    for c in session.scalars(
        select(GateCheck).where(GateCheck.finding_id.in_(ids)).order_by(GateCheck.id)
    ):
        checks[c.finding_id].append(c)
    states = _states_for(session, ids)
    last_ids = [s.last_resolution_id for s in states.values() if s.last_resolution_id]
    last_res = (
        {r.id: r for r in session.scalars(select(Resolution).where(Resolution.id.in_(last_ids)))}
        if last_ids
        else {}
    )
    out = []
    for f in findings:
        review = reviews.get(f.review_id)
        pr = prs.get(review.pull_request_id) if review else None
        repo = repos.get(pr.repository_id) if pr else None
        ev = f.evidence if isinstance(f.evidence, dict) else {}
        verifier = ev.get("verifier") if isinstance(ev.get("verifier"), dict) else None
        signals = (verifier or {}).get("corroboration") or ev.get("static_signals") or []
        state = states.get(f.id)
        last_id = state.last_resolution_id if state else None
        last = last_res.get(last_id) if last_id else None
        reason = (f.gate_reason or {}).get("rejection") if isinstance(f.gate_reason, dict) else None
        out.append(
            FindingOut(
                id=f.id,
                key=f.external_key,
                review_id=f.review_id,
                pull_request_id=pr.id if pr else 0,
                repository=RepoRef(id=repo.id, full_name=repo.full_name)
                if repo
                else RepoRef(id=0, full_name=""),
                title=f.title,
                category=f.category,
                severity=f.severity,
                confidence=round(float(f.confidence or 0), 3),
                file_path=f.file_path,
                line_start=f.line_start,
                line_end=f.line_end,
                line_range=[f.line_start, f.line_end],
                explanation=f.description,
                # teaching mode: hidden until the reveal window (ido.teaching)
                suggested_fix=visible_suggested_fix(f),
                evidence=Evidence(
                    quotes=[str(q) for q in (ev.get("quotes") or [])],
                    hunk_header=f.hunk_header,
                    verifier={k: v for k, v in verifier.items() if k != "corroboration"}
                    if verifier
                    else None,
                    static_signals=list(signals) if isinstance(signals, list) else [signals],
                ),
                source=provenance(f, review),
                gate_status=f.gate_status,
                gate_reason=str(reason) if reason else None,
                gate_checks=[
                    GateCheckOut(name=c.check_name, result=c.result, detail=c.detail or {})
                    for c in checks.get(f.id, [])
                ],
                proof=proof_out(f),
                comment_posted=f.comment_id is not None,
                status=state.status if state else FindingStatus.open.value,  # type: ignore[arg-type]
                last_resolution=resolution_out(last) if last else None,
                created_at=iso(f.created_at),
            )
        )
    return out


def audit_out(e: AuditEvent) -> AuditEventOut:
    return AuditEventOut(
        id=e.id,
        occurred_at=iso(e.occurred_at),
        actor=e.actor,
        action=e.action,
        entity_type=e.entity_type,
        entity_id=e.entity_id,
        job_id=str(e.job_id) if e.job_id else None,
        payload=e.payload or {},
    )


def _int(value: str) -> int | None:
    return int(value) if value.isdigit() else None


def audit_contexts(
    session: Session, events: Sequence[AuditEvent]
) -> dict[int, AuditContext | None]:
    """event id -> its repository and PR, resolved for the whole page at once: through the
    job, else the entity (pull_request, review_job, review, finding, fix_request)."""
    job_of: dict[int, uuid.UUID] = {}
    entity_of: dict[int, tuple[str, int]] = {}
    for e in events:
        job_id = e.job_id
        if job_id is None and e.entity_type == "review_job":
            try:
                job_id = uuid.UUID(e.entity_id)
            except ValueError:
                job_id = None
        if job_id is not None:
            job_of[e.id] = job_id
        elif e.entity_type in ("pull_request", "review", "finding", "fix_request"):
            n = _int(e.entity_id or "")
            if n is not None:
                entity_of[e.id] = (e.entity_type, n)

    def wanted(kind: str) -> list[int]:
        return list({n for k, n in entity_of.values() if k == kind})

    pr_by_job: dict[uuid.UUID, int] = {}
    if job_of:
        pr_by_job = dict(
            session.execute(
                select(ReviewJob.id, ReviewJob.pull_request_id).where(
                    ReviewJob.id.in_(set(job_of.values()))
                )
            ).all()
        )
    pr_by: dict[tuple[str, int], int] = {("pull_request", n): n for n in wanted("pull_request")}
    if ids := wanted("review"):
        for rid, pr in session.execute(
            select(Review.id, Review.pull_request_id).where(Review.id.in_(ids))
        ).all():
            pr_by[("review", int(rid))] = int(pr)
    if ids := wanted("finding"):
        for fid, pr in session.execute(
            select(Finding.id, Review.pull_request_id)
            .join(Review, Review.id == Finding.review_id)
            .where(Finding.id.in_(ids))
        ).all():
            pr_by[("finding", int(fid))] = int(pr)
    if ids := wanted("fix_request"):
        for xid, pr in session.execute(
            select(FixRequest.id, Review.pull_request_id)
            .join(Finding, Finding.id == FixRequest.finding_id)
            .join(Review, Review.id == Finding.review_id)
            .where(FixRequest.id.in_(ids))
        ).all():
            pr_by[("fix_request", int(xid))] = int(pr)

    pr_of_event: dict[int, int] = {}
    for eid, job_id in job_of.items():
        if job_id in pr_by_job:
            pr_of_event[eid] = int(pr_by_job[job_id])
    for eid, key in entity_of.items():
        if key in pr_by:
            pr_of_event[eid] = pr_by[key]
    prs = (
        {
            p.id: p
            for p in session.scalars(
                select(PullRequest).where(PullRequest.id.in_(set(pr_of_event.values())))
            )
        }
        if pr_of_event
        else {}
    )
    repos = (
        {
            r.id: r
            for r in session.scalars(
                select(Repository).where(Repository.id.in_({p.repository_id for p in prs.values()}))
            )
        }
        if prs
        else {}
    )
    out: dict[int, AuditContext | None] = {}
    for e in events:
        event_pr = prs.get(pr_of_event.get(e.id, -1))
        repo = repos.get(event_pr.repository_id) if event_pr else None
        out[e.id] = (
            AuditContext(
                repository_id=repo.id,
                repository_full_name=repo.full_name,
                pull_request_id=event_pr.id,
                pull_request_number=event_pr.number,
                pull_request_title=event_pr.title or f"Pull request #{event_pr.number}",
            )
            if event_pr and repo
            else None
        )
    return out


def audit_events_out(session: Session, events: Sequence[AuditEvent]) -> list[AuditEventOut]:
    contexts = audit_contexts(session, events)
    return [audit_out(e).model_copy(update={"context": contexts.get(e.id)}) for e in events]

"""/api/v1 — the spec's API Specification, plus the reads the dashboard needs.

Spec endpoints (Base URL /api/v1):
  POST /repositories/install-callback      GET  /repositories
  GET  /pull-requests                      GET  /pull-requests/{id}
  POST /webhooks/github                    GET  /pull-requests/{id}/findings
  GET  /pull-requests/{id}/agent-findings  POST /pull-requests/{id}/reanalyze
  POST /findings/{id}/resolve
Additions (same auth and error rules): GET /me, /repositories/{id},
/jobs/{id}, /findings, /findings/{id}, /findings/{id}/resolutions,
/pull-requests/{id}/audit, /audit-events, /stats/summary, /stats/benchmark, /stats/spend,
/stats/acceptance, /stats/overview, /stats/trust, /audit-events/facets.
(/metrics/summary and /metrics/benchmark stay as deprecated aliases: ad blockers block
URLs containing "metrics", so the dashboard uses the /stats paths.)

Every read is scoped to the caller's repositories; a resource outside that
scope answers 404 (not 403), so ids of other tenants cannot be probed.
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from sqlalchemy import String, case, cast, false, func, or_, select
from sqlalchemy.orm import Session

from ido.api.deps import get_session
from ido.api.routers.webhooks import github_webhook
from ido.api.v1 import views
from ido.api.v1.auth import Principal, require
from ido.api.v1.errors import ApiError, ErrorResponse
from ido.api.v1.schemas import (
    AcceptanceOut,
    ActionCount,
    ActorCount,
    AgentFindingsOut,
    AgentGroup,
    AuditFacetsOut,
    AuditList,
    BenchmarkOut,
    BenchmarkRunOut,
    CategoryRate,
    FindingList,
    FindingOut,
    InstallCallbackOut,
    InstallCallbackRequest,
    JobOut,
    MeOut,
    OverviewOut,
    PullRequestDetail,
    PullRequestList,
    ReanalyzeOut,
    RepositoryList,
    RepositoryOut,
    ResolutionList,
    ResolveRequest,
    ResolveResponse,
    SpendOut,
    SummaryOut,
    TrustOut,
)
from ido.audit.service import audit
from ido.core.config import get_settings
from ido.db.models import (
    AuditEvent,
    EvalRun,
    Finding,
    FixRequest,
    Installation,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
)
from ido.db.models_human import FindingState, FindingStatus, Resolution, Role, Scope
from ido.installations import service as installations
from ido.queue.enqueue import enqueue_review_job
from ido.resolution.service import ResolutionError, apply_resolution
from ido.review.ingest import create_review_job

READ = require(Scope.read)
RESOLVE = require(Scope.resolve, write=True)
ADMIN = require(Scope.admin, write=True)

_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409, 422, 429, 503)
}

router = APIRouter(prefix="/api/v1", responses=_ERRORS)

# The spec's benchmark pass criteria (BRD 9 / Testing Strategy).
BENCHMARK_TARGETS = {"f1": 0.75, "falsePositiveRate": 0.15, "lineGroundingAccuracy": 0.98}

PageQ = Query(default=1, ge=1, le=10_000)
PerPageQ = Query(default=25, ge=1, le=100, alias="perPage")


def _not_found(what: str) -> ApiError:
    return ApiError(404, "NOT_FOUND", f"{what} not found.")


def _scoped_repos(principal: Principal) -> Any:
    q = select(Repository)
    if principal.allowed_repositories is not None:
        q = q.where(Repository.full_name.in_(principal.allowed_repositories))
    return q


def _own_prs_only(principal: Principal) -> Any:
    """SQL condition for a `student` principal: in their own-only repositories just the
    pull requests they authored (GitHub numeric id). None when nothing is restricted."""
    if not principal.own_only_repositories:
        return None
    restricted = select(Repository.id).where(
        Repository.full_name.in_(principal.own_only_repositories)
    )
    mine = (
        PullRequest.author_github_id == principal.github_id
        if principal.github_id is not None
        else false()
    )
    return or_(PullRequest.repository_id.not_in(restricted), mine)


def _get_pr(session: Session, principal: Principal, pr_id: int) -> tuple[PullRequest, Repository]:
    pr = session.get(PullRequest, pr_id)
    repo = session.get(Repository, pr.repository_id) if pr else None
    if pr is None or repo is None or not principal.can_see_pr(repo.full_name, pr.author_github_id):
        raise _not_found("Pull request")
    return pr, repo


def _get_finding(session: Session, principal: Principal, finding_id: int) -> Finding:
    finding = session.get(Finding, finding_id)
    if finding is None:
        raise _not_found("Finding")
    review = session.get(Review, finding.review_id)
    if review is None:
        raise _not_found("Finding")
    _get_pr(session, principal, review.pull_request_id)  # scope check, 404 outside it
    return finding


# --- identity -----------------------------------------------------------------------


@router.get("/me", response_model=MeOut, tags=["auth"], summary="Who am I (role, scopes)")
def me(principal: Principal = Depends(READ)) -> MeOut:
    return MeOut(
        login=principal.login,
        role=principal.role,
        scopes=sorted(principal.scopes),
        allowed_repositories=sorted(principal.allowed_repositories)
        if principal.allowed_repositories is not None
        else None,
        key_prefix=principal.key_prefix,
    )


# --- repositories ---------------------------------------------------------------------


@router.post(
    "/repositories/install-callback",
    response_model=InstallCallbackOut,
    tags=["repositories"],
    summary="Register an installation's repositories after the GitHub App install",
)
def install_callback(
    body: InstallCallbackRequest,
    session: Session = Depends(get_session),
    principal: Principal = Depends(ADMIN),
) -> InstallCallbackOut:
    from ido.github.auth import GitHubAuthError
    from ido.github.client import GitHubError

    try:
        result = installations.register_from_callback(
            session,
            installation_id=body.installation_id,
            setup_action=body.setup_action,
            actor=principal.actor,
            fetcher=installations.fetch_installation_from_github,
        )
    except GitHubAuthError:
        session.rollback()
        raise ApiError(
            503,
            "GITHUB_APP_NOT_CONFIGURED",
            "The server has no GitHub App credentials, so the installation cannot be verified.",
        ) from None
    except GitHubError as exc:
        session.rollback()
        if exc.status in (401, 403, 404):
            raise ApiError(
                404, "INSTALLATION_NOT_FOUND", "GitHub does not know this installation."
            ) from None
        raise ApiError(503, "GITHUB_UNAVAILABLE", "GitHub could not be reached.") from None
    session.commit()
    inst: Installation = result["installation"]
    return InstallCallbackOut(
        installation=views.installation_out(inst),
        repositories=views.repositories_out(session, result["repositories"]),
    )


@router.get(
    "/repositories",
    response_model=RepositoryList,
    tags=["repositories"],
    summary="List registered repositories with installation status",
)
def list_repositories(
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    q: str | None = Query(default=None, max_length=200, description="Search by name"),
    active: bool | None = Query(default=None),
    sort: Literal["name", "activity"] = Query(
        default="name", description="name | activity: most recently reviewed first, then name"
    ),
    with_pull_requests: bool = Query(
        default=False,
        alias="withPullRequests",
        description="true: only repositories Ido has reviewed a pull request in",
    ),
    page: int = PageQ,
    per_page: int = PerPageQ,
) -> RepositoryList:
    query = _scoped_repos(principal)
    own = _own_prs_only(principal)
    own_where = [own] if own is not None else []
    if q:
        query = query.where(Repository.full_name.ilike(f"%{_like(q)}%", escape="\\"))
    if active is not None:
        query = query.where(Repository.is_active.is_(active))
    if with_pull_requests:
        query = query.where(
            select(Review.id)
            .join(PullRequest, PullRequest.id == Review.pull_request_id)
            .where(PullRequest.repository_id == Repository.id, *own_where)
            .exists()
        )
    total = views.count_of(session, query)
    if sort == "activity":
        last = (
            select(
                PullRequest.repository_id.label("repo_id"),
                func.max(Review.created_at).label("last_review"),
            )
            .join(Review, Review.pull_request_id == PullRequest.id)
            .where(*own_where)
            .group_by(PullRequest.repository_id)
            .subquery()
        )
        query = query.outerjoin(last, last.c.repo_id == Repository.id).order_by(
            case((last.c.last_review.is_(None), 1), else_=0),
            last.c.last_review.desc(),
            Repository.full_name,
        )
    else:
        query = query.order_by(Repository.full_name)
    repos = session.scalars(query.offset((page - 1) * per_page).limit(per_page)).all()
    return RepositoryList(
        data=views.repositories_out(session, repos, own),
        pagination=views.paginate(total, page, per_page),
    )


@router.get("/repositories/{repository_id}", response_model=RepositoryOut, tags=["repositories"])
def get_repository(
    repository_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
) -> RepositoryOut:
    repo = session.get(Repository, repository_id)
    if repo is None or not principal.can_see(repo.full_name):
        raise _not_found("Repository")
    return views.repositories_out(session, [repo], _own_prs_only(principal))[0]


def _like(text: str) -> str:
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


# --- pull requests ------------------------------------------------------------------


@router.get(
    "/pull-requests",
    response_model=PullRequestList,
    tags=["pull requests"],
    summary="List tracked PRs with filters",
)
def list_pull_requests(
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    repository_id: int | None = Query(default=None, alias="repositoryId"),
    state: str | None = Query(default=None, max_length=20, description="open | closed"),
    q: str | None = Query(default=None, max_length=200, description="Title or #number"),
    sort: Literal["newest", "updated"] = Query(
        default="newest",
        description="newest: first seen first (stable) | updated: last updated first",
    ),
    review: Literal["reviewed", "in_progress", "failed", "not_reviewed"] | None = Query(
        default=None, description="State of the latest review job"
    ),
    severity: Literal["critical", "high", "medium", "low"] | None = Query(
        default=None, description="The latest review has at least one finding of this severity"
    ),
    has_findings: bool | None = Query(default=None, alias="hasFindings"),
    page: int = PageQ,
    per_page: int = PerPageQ,
) -> PullRequestList:
    repo_ids = select(_scoped_repos(principal).subquery().c.id)
    query = select(PullRequest).where(PullRequest.repository_id.in_(repo_ids))
    if (own := _own_prs_only(principal)) is not None:
        query = query.where(own)
    if repository_id is not None:
        query = query.where(PullRequest.repository_id == repository_id)
    if state:
        query = query.where(PullRequest.state == state)
    if q:
        needle = q.strip().lstrip("#")
        cond: Any = PullRequest.title.ilike(f"%{_like(needle)}%", escape="\\")
        if needle.isdigit():
            cond = or_(cond, PullRequest.number == int(needle))
        query = query.where(cond)
    if review is not None:
        query = query.where(_latest_job_condition(review))
    if severity is not None or has_findings is not None:
        latest_rid = (
            select(func.max(Review.id))
            .where(Review.pull_request_id == PullRequest.id)
            .correlate(PullRequest)
            .scalar_subquery()
        )
        kept = select(Finding.id).where(
            Finding.review_id == latest_rid, Finding.gate_status != "rejected"
        )
        if severity is not None:
            query = query.where(kept.where(Finding.severity == severity).exists())
        if has_findings is not None:
            query = query.where(kept.exists() if has_findings else ~kept.exists())
    total = views.count_of(session, query)
    order = (
        (PullRequest.updated_at.desc(), PullRequest.id.desc())
        if sort == "updated"
        else (PullRequest.id.desc(),)
    )
    prs = session.scalars(
        query.order_by(*order).offset((page - 1) * per_page).limit(per_page)
    ).all()
    repos = {
        r.id: r
        for r in session.scalars(
            select(Repository).where(Repository.id.in_({p.repository_id for p in prs}))
        )
    }
    return PullRequestList(
        data=views.pull_requests_out(session, prs, repos, admin=_is_admin(principal)),
        pagination=views.paginate(total, page, per_page),
    )


def _latest_job_condition(review: str) -> Any:
    """SQL condition on a PR's latest review job (same pick as views._latest_jobs)."""
    jobs = select(ReviewJob.id).where(ReviewJob.pull_request_id == PullRequest.id)
    if review == "not_reviewed":
        return ~jobs.exists()
    latest_status = (
        select(ReviewJob.status)
        .where(ReviewJob.pull_request_id == PullRequest.id)
        .order_by(ReviewJob.enqueued_at.desc(), ReviewJob.id.desc())
        .limit(1)
        .correlate(PullRequest)
        .scalar_subquery()
    )
    statuses = {
        "reviewed": ("succeeded",),
        "in_progress": ("queued", "running"),
        "failed": ("failed", "dead"),
    }[review]
    return latest_status.in_(statuses)


@router.get(
    "/pull-requests/{pr_id}",
    response_model=PullRequestDetail,
    tags=["pull requests"],
    summary="PR details and review status",
)
def get_pull_request(
    pr_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
) -> PullRequestDetail:
    pr, repo = _get_pr(session, principal, pr_id)
    base = views.pull_requests_out(session, [pr], {repo.id: repo}, admin=_is_admin(principal))[0]
    jobs = session.scalars(
        select(ReviewJob)
        .where(ReviewJob.pull_request_id == pr.id)
        .order_by(ReviewJob.enqueued_at.desc(), ReviewJob.id.desc())
        .limit(20)
    ).all()
    latest_id = views.latest_review_ids(session, [pr.id]).get(pr.id)
    latest = session.get(Review, latest_id) if latest_id else None
    return PullRequestDetail(
        **base.model_dump(),
        jobs=[views.job_out(j, admin=_is_admin(principal)) for j in jobs],
        latest_review=views.review_out(latest, views.review_modes(session, [latest])[latest.id])
        if latest
        else None,
        reviews=views.review_briefs(session, pr.id),
    )


def _review_for(session: Session, pr: PullRequest, review_id: int | None) -> Review | None:
    if review_id is None:
        latest = views.latest_review_ids(session, [pr.id]).get(pr.id)
        return session.get(Review, latest) if latest else None
    review = session.get(Review, review_id)
    if review is None or review.pull_request_id != pr.id:
        raise _not_found("Review")
    return review


_SEVERITY_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def _sort_findings(findings: list[Finding]) -> list[Finding]:
    return sorted(
        findings,
        key=lambda f: (_SEVERITY_ORDER.get(f.severity, 9), -float(f.confidence or 0), f.id),
    )


@router.get(
    "/pull-requests/{pr_id}/findings",
    response_model=FindingList,
    tags=["analysis"],
    summary="Aggregated findings for a PR (latest review by default)",
)
def pr_findings(
    pr_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    review_id: int | None = Query(default=None, alias="reviewId"),
    status: Literal["OPEN", "RESOLVED", "DISMISSED", "FALSE_POSITIVE"] | None = Query(default=None),
    include_rejected: bool = Query(
        default=False,
        alias="includeRejected",
        description="Also return findings the verification gate rejected (never posted).",
    ),
) -> FindingList:
    pr, _ = _get_pr(session, principal, pr_id)
    review = _review_for(session, pr, review_id)
    findings: list[Finding] = []
    if review is not None:
        query = select(Finding).where(Finding.review_id == review.id)
        if not include_rejected:
            query = query.where(Finding.gate_status != "rejected")
        query = _status_filter(query, status)
        findings = _sort_findings(list(session.scalars(query)))
    return FindingList(
        data=views.findings_out(session, findings),
        pagination=views.paginate(len(findings), 1, max(1, len(findings))),
    )


def _status_filter(query: Any, status: str | None) -> Any:
    if not status:
        return query
    query = query.outerjoin(FindingState, FindingState.finding_id == Finding.id)
    if status == FindingStatus.open.value:
        return query.where(
            or_(FindingState.status.is_(None), FindingState.status == FindingStatus.open.value)
        )
    return query.where(FindingState.status == status)


@router.get(
    "/pull-requests/{pr_id}/agent-findings",
    response_model=AgentFindingsOut,
    tags=["analysis"],
    summary="Raw per-agent/per-tool findings before aggregation (incl. gate-rejected)",
)
def pr_agent_findings(
    pr_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    review_id: int | None = Query(default=None, alias="reviewId"),
) -> AgentFindingsOut:
    pr, _ = _get_pr(session, principal, pr_id)
    review = _review_for(session, pr, review_id)
    if review is None:
        return AgentFindingsOut(pull_request_id=pr.id, review_id=None, groups=[])
    findings = _sort_findings(
        list(session.scalars(select(Finding).where(Finding.review_id == review.id)))
    )
    groups: dict[str, list[FindingOut]] = defaultdict(list)
    for out in views.findings_out(session, findings):
        groups[out.source.name].append(out)
    return AgentFindingsOut(
        pull_request_id=pr.id,
        review_id=review.id,
        groups=[
            AgentGroup(
                agent=name,
                kind=items[0].source.kind,
                agent_type=items[0].source.agent_type,
                model=items[0].source.model,
                prompt_version=items[0].source.prompt_version,
                findings=items,
            )
            for name, items in sorted(groups.items())
        ],
    )


@router.post(
    "/pull-requests/{pr_id}/reanalyze",
    response_model=ReanalyzeOut,
    status_code=202,
    tags=["analysis"],
    summary="Manually re-trigger review (retries/demo)",
)
def reanalyze(
    pr_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(RESOLVE),
) -> ReanalyzeOut:
    pr, repo = _get_pr(session, principal, pr_id)
    if get_settings().paused:
        raise ApiError(503, "PAUSED", "Ido is paused by the operator; try again later.")
    if not repo.is_active:
        raise ApiError(409, "REPOSITORY_INACTIVE", "This repository is deactivated.")
    if (repo.config or {}).get("demo"):
        raise ApiError(409, "DEMO_REPOSITORY", "Demo repositories cannot be re-analyzed.")
    active = session.scalar(
        select(ReviewJob.id).where(
            ReviewJob.pull_request_id == pr.id, ReviewJob.status.in_(("queued", "running"))
        )
    )
    if active is not None:
        raise ApiError(
            409, "REVIEW_IN_PROGRESS", "A review of this PR is already queued or running."
        )
    job = create_review_job(session, pr, trigger="manual")
    audit(
        session,
        actor=principal.actor,
        action="reanalyze_requested",
        entity_type="pull_request",
        entity_id=pr.id,
        job_id=job.id,
        payload={"via": "api"},
    )
    try:
        enqueue_review_job(str(job.id))
    except Exception:  # noqa: BLE001 - Redis down: nothing half-written
        session.rollback()
        raise ApiError(503, "QUEUE_UNAVAILABLE", "The review queue is unavailable.") from None
    session.commit()
    return ReanalyzeOut(status="enqueued", job=views.job_out(job, admin=_is_admin(principal)))


@router.get(
    "/pull-requests/{pr_id}/audit",
    response_model=AuditList,
    tags=["audit"],
    summary="Audit trail of one PR: jobs, pipeline steps, findings, resolutions",
)
def pr_audit(
    pr_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    page: int = PageQ,
    per_page: int = Query(default=50, ge=1, le=200, alias="perPage"),
) -> AuditList:
    pr, _ = _get_pr(session, principal, pr_id)
    query = select(AuditEvent).where(_pr_audit_condition(session, pr))
    total = views.count_of(session, query)
    events = session.scalars(
        query.order_by(AuditEvent.id.desc()).offset((page - 1) * per_page).limit(per_page)
    ).all()
    return AuditList(
        data=views.audit_events_out(session, events),
        pagination=views.paginate(total, page, per_page),
    )


def _pr_audit_condition(session: Session, pr: PullRequest) -> Any:
    job_ids = list(session.scalars(select(ReviewJob.id).where(ReviewJob.pull_request_id == pr.id)))
    finding_ids = [
        str(i)
        for i in session.scalars(
            select(Finding.id)
            .join(Review, Review.id == Finding.review_id)
            .where(Review.pull_request_id == pr.id)
        )
    ]
    fix_ids = [
        str(i)
        for i in session.scalars(
            select(FixRequest.id)
            .join(Finding, Finding.id == FixRequest.finding_id)
            .join(Review, Review.id == Finding.review_id)
            .where(Review.pull_request_id == pr.id)
        )
    ]
    conds: list[Any] = [
        (AuditEvent.entity_type == "pull_request") & (AuditEvent.entity_id == str(pr.id))
    ]
    if job_ids:
        conds.append(AuditEvent.job_id.in_(job_ids))
        conds.append(
            (AuditEvent.entity_type == "review_job")
            & AuditEvent.entity_id.in_([str(j) for j in job_ids])
        )
    if finding_ids:
        conds.append((AuditEvent.entity_type == "finding") & AuditEvent.entity_id.in_(finding_ids))
    if fix_ids:
        conds.append((AuditEvent.entity_type == "fix_request") & AuditEvent.entity_id.in_(fix_ids))
    return or_(*conds)


# --- jobs --------------------------------------------------------------------------------


def _is_admin(principal: Principal) -> bool:
    """Only a REPO_ADMIN sees a job's raw error line; other roles get its category."""
    return principal.role == Role.repo_admin.value


@router.get("/jobs/{job_id}", response_model=JobOut, tags=["analysis"], summary="Job status")
def get_job(
    job_id: str,
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
) -> JobOut:
    try:
        parsed = uuid.UUID(job_id)
    except ValueError:
        raise ApiError(400, "VALIDATION_ERROR", "Job ids are UUIDs.") from None
    job = session.get(ReviewJob, parsed)
    if job is None:
        raise _not_found("Job")
    _get_pr(session, principal, job.pull_request_id)
    return views.job_out(job, admin=_is_admin(principal))


# --- findings + resolution ----------------------------------------------------------------


@router.get(
    "/findings",
    response_model=FindingList,
    tags=["analysis"],
    summary="Search findings across repositories (latest review of each PR)",
)
def search_findings(
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    repository_id: int | None = Query(default=None, alias="repositoryId"),
    status: Literal["OPEN", "RESOLVED", "DISMISSED", "FALSE_POSITIVE"] | None = Query(default=None),
    severity: Literal["critical", "high", "medium", "low"] | None = Query(default=None),
    category: str | None = Query(default=None, max_length=40),
    q: str | None = Query(default=None, max_length=200, description="Title, file or key"),
    page: int = PageQ,
    per_page: int = PerPageQ,
) -> FindingList:
    repo_ids = select(_scoped_repos(principal).subquery().c.id)
    latest = (
        select(Review.pull_request_id, func.max(Review.id).label("rid"))
        .group_by(Review.pull_request_id)
        .subquery()
    )
    query = (
        select(Finding)
        .join(latest, latest.c.rid == Finding.review_id)
        .join(PullRequest, PullRequest.id == latest.c.pull_request_id)
        .where(PullRequest.repository_id.in_(repo_ids), Finding.gate_status != "rejected")
    )
    if (own := _own_prs_only(principal)) is not None:
        query = query.where(own)
    if repository_id is not None:
        query = query.where(PullRequest.repository_id == repository_id)
    if severity:
        query = query.where(Finding.severity == severity)
    if category:
        query = query.where(Finding.category == category)
    if q:
        needle = f"%{_like(q.strip())}%"
        query = query.where(
            or_(
                Finding.title.ilike(needle, escape="\\"),
                Finding.file_path.ilike(needle, escape="\\"),
                Finding.external_key.ilike(needle, escape="\\"),
            )
        )
    query = _status_filter(query, status)
    total = views.count_of(session, query)
    findings = session.scalars(
        query.order_by(Finding.id.desc()).offset((page - 1) * per_page).limit(per_page)
    ).all()
    return FindingList(
        data=views.findings_out(session, findings),
        pagination=views.paginate(total, page, per_page),
    )


@router.get("/findings/{finding_id}", response_model=FindingOut, tags=["analysis"])
def get_finding(
    finding_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
) -> FindingOut:
    finding = _get_finding(session, principal, finding_id)
    return views.findings_out(session, [finding])[0]


@router.post(
    "/findings/{finding_id}/resolve",
    response_model=ResolveResponse,
    tags=["resolution"],
    summary="Store a human resolution (RESOLVED, DISMISSED, FALSE_POSITIVE, REOPENED)",
)
def resolve_finding(
    finding_id: int,
    body: ResolveRequest,
    session: Session = Depends(get_session),
    principal: Principal = Depends(RESOLVE),
) -> ResolveResponse:
    finding = _get_finding(session, principal, finding_id)
    try:
        outcome = apply_resolution(
            session,
            finding=finding,
            action=body.resolution,
            reason=body.reason,
            actor=principal.actor,
            via="api",
        )
    except ResolutionError as exc:
        session.rollback()
        raise ApiError(exc.http_status, exc.code, exc.message) from None
    session.commit()
    return ResolveResponse(
        finding=views.findings_out(session, [finding])[0],
        resolution=views.resolution_out(outcome.resolution),
    )


@router.get(
    "/findings/{finding_id}/resolutions",
    response_model=ResolutionList,
    tags=["resolution"],
    summary="Resolution history of a finding (append-only)",
)
def finding_resolutions(
    finding_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
) -> ResolutionList:
    finding = _get_finding(session, principal, finding_id)
    rows = session.scalars(
        select(Resolution).where(Resolution.finding_id == finding.id).order_by(Resolution.id)
    ).all()
    return ResolutionList(data=[views.resolution_out(r) for r in rows])


# --- audit -------------------------------------------------------------------------------


def _repo_audit_condition(repository_id: int) -> Any:
    """SQL: the audit event belongs to a pull request of this repository (through its job,
    or an entity: the PR, a review, a finding, a fix), or to the repository itself."""
    prs = select(PullRequest.id).where(PullRequest.repository_id == repository_id)
    reviews = select(Review.id).where(Review.pull_request_id.in_(prs))
    findings = select(Finding.id).where(Finding.review_id.in_(reviews))
    fixes = select(FixRequest.id).where(FixRequest.finding_id.in_(findings))

    def entity(kind: str, ids: Any) -> Any:
        col = ids.selected_columns[0]
        return (AuditEvent.entity_type == kind) & AuditEvent.entity_id.in_(
            ids.with_only_columns(cast(col, String))
        )

    return or_(
        AuditEvent.job_id.in_(select(ReviewJob.id).where(ReviewJob.pull_request_id.in_(prs))),
        entity("pull_request", prs),
        entity("review", reviews),
        entity("finding", findings),
        entity("fix_request", fixes),
        (AuditEvent.entity_type == "repository") & (AuditEvent.entity_id == str(repository_id)),
    )


def _audit_conditions(
    session: Session,
    principal: Principal,
    *,
    pull_request_id: int | None,
    repository_id: int | None,
    actor_kind: str | None,
    since: date | None,
    until: date | None,
    entity_type: str | None,
) -> list[Any]:
    """Every audit filter except action/actor, with the scope rule: a key limited to some
    repositories must filter by a pull request or a repository it can see."""
    conds: list[Any] = []
    if pull_request_id is not None:
        pr, _ = _get_pr(session, principal, pull_request_id)
        conds.append(_pr_audit_condition(session, pr))
    if repository_id is not None:
        repo = session.get(Repository, repository_id)
        if (
            repo is None
            or not principal.can_see(repo.full_name)
            or repo.full_name in principal.own_only_repositories
        ):
            raise _not_found("Repository")
        conds.append(_repo_audit_condition(repo.id))
    if principal.allowed_repositories is not None and not conds:
        raise ApiError(
            403,
            "SCOPE_REQUIRED",
            "Keys limited to some repositories must filter by pullRequestId or repositoryId.",
        )
    if actor_kind == "person":
        conds.append(AuditEvent.actor.like("user:%"))
    elif actor_kind == "ido":
        conds.append(AuditEvent.actor.not_like("user:%"))
    if since is not None:
        conds.append(AuditEvent.occurred_at >= datetime.combine(since, time.min))
    if until is not None:
        conds.append(AuditEvent.occurred_at < datetime.combine(until + timedelta(days=1), time.min))
    if entity_type:
        conds.append(AuditEvent.entity_type == entity_type)
    return conds


ActorKindQ = Query(default=None, alias="actorKind", description="person | ido")
SinceQ = Query(default=None, description="YYYY-MM-DD (UTC, inclusive)")
UntilQ = Query(default=None, description="YYYY-MM-DD (UTC, inclusive)")


@router.get(
    "/audit-events/facets",
    response_model=AuditFacetsOut,
    tags=["audit"],
    summary="What the audit filters can offer: actions and actors with counts",
)
def audit_event_facets(
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    pull_request_id: int | None = Query(default=None, alias="pullRequestId"),
    repository_id: int | None = Query(default=None, alias="repositoryId"),
    actor_kind: Literal["person", "ido"] | None = ActorKindQ,
    since: date | None = SinceQ,
    until: date | None = UntilQ,
    entity_type: str | None = Query(default=None, max_length=40, alias="entityType"),
) -> AuditFacetsOut:
    conds = _audit_conditions(
        session,
        principal,
        pull_request_id=pull_request_id,
        repository_id=repository_id,
        actor_kind=actor_kind,
        since=since,
        until=until,
        entity_type=entity_type,
    )
    actions = session.execute(
        select(AuditEvent.action, func.count(AuditEvent.id))
        .where(*conds)
        .group_by(AuditEvent.action)
        .order_by(func.count(AuditEvent.id).desc(), AuditEvent.action)
    ).all()
    actors = session.execute(
        select(AuditEvent.actor, func.count(AuditEvent.id))
        .where(*conds)
        .group_by(AuditEvent.actor)
        .order_by(func.count(AuditEvent.id).desc(), AuditEvent.actor)
    ).all()
    first, last = session.execute(
        select(func.min(AuditEvent.occurred_at), func.max(AuditEvent.occurred_at)).where(*conds)
    ).one()
    return AuditFacetsOut(
        actions=[ActionCount(action=a, count=int(n)) for a, n in actions],
        actors=[ActorCount(actor=a, count=int(n)) for a, n in actors],
        first_at=views.iso(first),
        last_at=views.iso(last),
    )


@router.get(
    "/audit-events",
    response_model=AuditList,
    tags=["audit"],
    summary="Query the append-only audit log",
)
def list_audit_events(
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    pull_request_id: int | None = Query(default=None, alias="pullRequestId"),
    repository_id: int | None = Query(default=None, alias="repositoryId"),
    action: str | None = Query(
        default=None, max_length=2000, description="One action or a comma-separated list"
    ),
    actor: str | None = Query(default=None, max_length=200),
    actor_kind: Literal["person", "ido"] | None = ActorKindQ,
    since: date | None = SinceQ,
    until: date | None = UntilQ,
    entity_type: str | None = Query(default=None, max_length=40, alias="entityType"),
    page: int = PageQ,
    per_page: int = Query(default=50, ge=1, le=200, alias="perPage"),
) -> AuditList:
    conds = _audit_conditions(
        session,
        principal,
        pull_request_id=pull_request_id,
        repository_id=repository_id,
        actor_kind=actor_kind,
        since=since,
        until=until,
        entity_type=entity_type,
    )
    query = select(AuditEvent).where(*conds)
    if action:
        actions = [a.strip() for a in action.split(",") if a.strip()]
        if actions:
            query = query.where(AuditEvent.action.in_(actions))
    if actor:
        query = query.where(AuditEvent.actor == actor)
    total = views.count_of(session, query)
    events = session.scalars(
        query.order_by(AuditEvent.id.desc()).offset((page - 1) * per_page).limit(per_page)
    ).all()
    return AuditList(
        data=views.audit_events_out(session, events),
        pagination=views.paginate(total, page, per_page),
    )


# --- metrics -----------------------------------------------------------------------------


@router.get(
    "/stats/summary",
    response_model=SummaryOut,
    tags=["stats"],
    summary="Dashboard summary: counts, statuses, human dismissal rate per category",
)
@router.get(
    "/metrics/summary",
    response_model=SummaryOut,
    tags=["stats"],
    deprecated=True,
    summary="Alias of /stats/summary (kept for older clients)",
)
def metrics_summary(
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
) -> SummaryOut:
    repo_ids = list(session.scalars(select(_scoped_repos(principal).subquery().c.id)))
    pr_q = select(PullRequest.id).where(PullRequest.repository_id.in_(repo_ids))
    if (own := _own_prs_only(principal)) is not None:
        pr_q = pr_q.where(own)
    pr_ids = list(session.scalars(pr_q))
    jobs_by_status: dict[str, int] = defaultdict(int)
    if pr_ids:
        for status in session.scalars(
            select(ReviewJob.status).where(ReviewJob.pull_request_id.in_(pr_ids))
        ):
            jobs_by_status[status] += 1
    latest = views.latest_review_ids(session, pr_ids)
    findings = (
        list(
            session.scalars(
                select(Finding).where(
                    Finding.review_id.in_(latest.values()), Finding.gate_status != "rejected"
                )
            )
        )
        if latest
        else []
    )
    states: dict[int, str] = (
        {
            s.finding_id: s.status
            for s in session.scalars(
                select(FindingState).where(FindingState.finding_id.in_([f.id for f in findings]))
            )
        }
        if findings
        else {}
    )
    counts = views.finding_counts(findings, states)
    per_cat: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    for f in findings:
        per_cat[f.category]["findings"] += 1
        per_cat[f.category][states.get(f.id, FindingStatus.open.value)] += 1
    rates = []
    for cat, c in sorted(per_cat.items()):
        decided = c["DISMISSED"] + c["FALSE_POSITIVE"] + c["RESOLVED"]
        rates.append(
            CategoryRate(
                category=cat,
                findings=c["findings"],
                dismissed=c["DISMISSED"],
                false_positive=c["FALSE_POSITIVE"],
                resolved=c["RESOLVED"],
                dismissal_rate=round((c["DISMISSED"] + c["FALSE_POSITIVE"]) / decided, 3)
                if decided
                else None,
            )
        )
    recent: list[AuditEvent] = []
    if pr_ids:
        recent = list(
            session.scalars(
                select(AuditEvent)
                .where(AuditEvent.actor.like("user:%"))
                .order_by(AuditEvent.id.desc())
                .limit(50)
            )
        )
        if principal.allowed_repositories is not None:
            allowed_prs = {str(p) for p in pr_ids}
            recent = [
                e
                for e in recent
                if str((e.payload or {}).get("pull_request_id")) in allowed_prs
                or (e.entity_type == "pull_request" and e.entity_id in allowed_prs)
            ]
    return SummaryOut(
        repositories=len(repo_ids),
        pull_requests=len(pr_ids),
        jobs_by_status=dict(jobs_by_status),
        findings=counts,
        human_dismissal_rate_by_category=rates,
        recent_activity=[views.audit_out(e) for e in recent[:10]],
    )


@router.get(
    "/stats/spend",
    response_model=SpendOut,
    tags=["stats"],
    summary="Usage and LLM spend: per day, per repository, per agent role, against the caps",
)
def stats_spend(
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    days: int = Query(default=30, ge=1, le=90, description="Window in UTC days, today included"),
) -> SpendOut:
    from ido.api.v1.spend import spend_overview

    return SpendOut.model_validate(spend_overview(session, principal, days=days))


@router.get(
    "/stats/acceptance",
    response_model=AcceptanceOut,
    tags=["stats"],
    summary="What happened to posted findings: accepted, fixed, dismissed, rejected, ignored",
)
def stats_acceptance(
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    days: int = Query(
        default=30, ge=1, le=365, description="Findings posted in the last N UTC days"
    ),
) -> AcceptanceOut:
    from ido.api.v1.acceptance import acceptance_overview

    return AcceptanceOut.model_validate(acceptance_overview(session, principal, days=days))


@router.get(
    "/stats/overview",
    response_model=OverviewOut,
    tags=["stats"],
    summary="Overview: reviews by how they ran, new and open findings, cost, time to review",
)
def stats_overview(
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    days: int = Query(default=30, ge=1, le=365, description="Window in UTC days, today included"),
) -> OverviewOut:
    from ido.api.v1.overview import overview

    return OverviewOut.model_validate(overview(session, principal, days=days))


@router.get(
    "/stats/trust",
    response_model=TrustOut,
    tags=["stats"],
    summary="Trust: findings posted and proven, clean-PR silence, cost and speed, money risk",
)
def stats_trust(
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    days: int = Query(default=30, ge=1, le=365, description="Window in UTC days, today included"),
) -> TrustOut:
    from ido.api.v1.trust import trust_overview

    return TrustOut.model_validate(trust_overview(session, principal, days=days))


@router.get(
    "/stats/benchmark",
    response_model=BenchmarkOut,
    tags=["stats"],
    summary="Benchmark runs (eval harness results) against the spec's targets",
)
@router.get(
    "/metrics/benchmark",
    response_model=BenchmarkOut,
    tags=["stats"],
    deprecated=True,
    summary="Alias of /stats/benchmark (kept for older clients)",
)
def metrics_benchmark(
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    include_simulated: bool = Query(
        default=True,
        alias="includeSimulated",
        description="Simulated (oracle) runs are machinery checks, flagged as such.",
    ),
    page: int = PageQ,
    per_page: int = PerPageQ,
) -> BenchmarkOut:
    query = select(EvalRun)
    if not include_simulated:
        query = query.where(EvalRun.simulated.is_(False))
    total = views.count_of(session, query)
    runs = session.scalars(
        query.order_by(EvalRun.id.desc()).offset((page - 1) * per_page).limit(per_page)
    ).all()
    return BenchmarkOut(
        targets=BENCHMARK_TARGETS,
        data=[
            BenchmarkRunOut(
                id=r.id,
                dataset=r.dataset_name,
                model=r.model,
                simulated=r.simulated,
                runs_per_case=r.runs_per_case,
                harness_version=r.harness_version,
                config_hash=r.config_hash,
                started_at=views.iso(r.started_at),
                finished_at=views.iso(r.finished_at),
                metrics=r.aggregate or {},
            )
            for r in runs
        ],
        pagination=views.paginate(total, page, per_page),
    )


# --- webhook alias ---------------------------------------------------------------------

# The spec places the webhook under /api/v1 too; same handler, same HMAC check.
router.add_api_route(
    "/webhooks/github",
    github_webhook,
    methods=["POST"],
    tags=["webhooks"],
    summary="Receive a signed GitHub webhook (HMAC-SHA256); enqueue review jobs",
    response_model=None,
)

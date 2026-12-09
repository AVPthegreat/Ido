"""Teaching mode endpoints: the concept glossary (public) and the faculty view.

  GET /api/v1/concepts                  public: every concept (title, summary, explanation, example)
  GET /api/v1/concepts/{id}             public: one concept (404 if unknown)
  GET /api/v1/teaching/overview         read: students, concepts, repeats, trend,
                                        top repeated mistakes, weekly timeline (JSON)
  GET /api/v1/teaching/overview/export  read: the same as CSV, one row per student and concept

The glossary is public on purpose: a student follows the link in a PR comment
without an Ido account. It is static teaching text, no customer data.

The faculty view is scoped like /stats/spend and /stats/acceptance (the key's
repositories), and a key without the `resolve` scope sees only its own pull
requests (ido.teaching.faculty).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy.orm import Session

from ido.api.deps import get_session
from ido.api.v1.auth import Principal, require
from ido.api.v1.errors import ApiError, ErrorResponse
from ido.api.v1.schemas import ApiModel
from ido.db.models_human import Role, Scope, User
from ido.teaching.faculty import MAX_DAYS, faculty_overview, overview_csv
from ido.teaching.glossary import glossary

READ = require(Scope.read)

router = APIRouter(
    prefix="/api/v1",
    responses={code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 422, 429)},
)


class ConceptExampleOut(ApiModel):
    language: str
    risky: str
    safer: str


class ConceptOut(ApiModel):
    id: str
    title: str
    category: str
    summary: str
    explanation: str
    question: str
    cwe: list[str]
    example: ConceptExampleOut


class ConceptList(ApiModel):
    data: list[ConceptOut]


class HalfOut(ApiModel):
    posted: int
    pull_requests: int
    findings_per_pr: float | None
    decided: int
    acted_rate: float | None


class StudentConceptOut(ApiModel):
    concept: str
    title: str
    posted: int
    pull_requests: int
    repeat: bool
    accepted: int
    fixed: int
    dismissed: int
    rejected: int
    ignored: int
    open: int


class StudentOut(ApiModel):
    login: str
    repositories: list[str]
    batches: list[str]
    pull_requests: int
    posted: int
    accepted: int
    fixed: int
    dismissed: int
    rejected: int
    ignored: int
    open: int
    decided: int
    acted_rate: float | None
    concepts: list[StudentConceptOut]
    repeat_concepts: list[str]
    first_half: HalfOut
    second_half: HalfOut
    trend: Literal["improving", "steady", "slipping"] | None


class ConceptTotalOut(ApiModel):
    concept: str
    title: str
    posted: int
    students: int
    repeat_students: int
    repeat_logins: list[str] = Field(
        description="students who were flagged for this concept in two or more pull requests "
        "(at most 50, sorted; the rest are counted in repeatLoginsMore)"
    )
    repeat_logins_more: int = Field(description="repeating students not listed in repeatLogins")


class TopRepeatOut(ApiModel):
    concept: str
    title: str
    repeat_students: int
    students: int
    posted: int
    logins: list[str] = Field(description="at most 50; the rest are counted in moreLogins")
    more_logins: int


class WeekConceptOut(ApiModel):
    concept: str
    title: str
    posted: int


class WeekOut(ApiModel):
    week_start_utc: str = Field(description="Monday (UTC) that starts the week")
    posted: int
    repeats: int = Field(
        description="findings on a concept the same student was flagged for in an earlier PR"
    )
    pull_requests: int
    students: int
    top_concepts: list[WeekConceptOut]


class TeachingRepoOut(ApiModel):
    id: int
    full_name: str
    installation_id: int
    level: str
    batch: str | None


class InstallationChoice(ApiModel):
    id: int
    account: str


class FacultyOptions(ApiModel):
    installations: list[InstallationChoice]
    repositories: list[str]
    batches: list[str]


class FacultyOut(ApiModel):
    scope: Literal["all", "repositories", "self"] = Field(
        description="self: a key without the resolve scope sees only its own pull requests"
    )
    days: int
    window_start_utc: str
    midpoint_utc: str
    generated_at_utc: str
    repositories: list[TeachingRepoOut]
    options: FacultyOptions
    students: list[StudentOut]
    concepts: list[ConceptTotalOut]
    top_repeats: list[TopRepeatOut] = Field(
        description="concepts ranked by how many students repeat them (at most 10)"
    )
    timeline: list[WeekOut] = Field(
        description="one entry per UTC week of the window, oldest first"
    )


@router.get("/concepts", response_model=ConceptList, tags=["teaching"], summary="Concept glossary")
def list_concepts() -> ConceptList:
    return ConceptList(data=[ConceptOut.model_validate(c.to_dict()) for c in glossary().concepts])


@router.get(
    "/concepts/{concept_id}", response_model=ConceptOut, tags=["teaching"], summary="One concept"
)
def get_concept(concept_id: str) -> ConceptOut:
    concept = glossary().get(concept_id[:48])
    if concept is None:
        raise ApiError(404, "NOT_FOUND", "No such concept.")
    return ConceptOut.model_validate(concept.to_dict())


DaysQ = Query(default=90, ge=1, le=MAX_DAYS, description="Findings posted in the last N UTC days")
InstallationQ = Query(default=None, alias="installationId", ge=1)
RepositoryQ = Query(default=None, max_length=200, description="owner/name")
BatchQ = Query(default=None, max_length=64)


def _overview(
    session: Session,
    principal: Principal,
    days: int,
    installation_id: int | None,
    repository: str | None,
    batch: str | None,
) -> dict:
    principal = _teaching_principal(session, principal)
    # A faculty key (REVIEWER) must be limited to its class repositories: without
    # an allowlist it would read every college's students on this server. The
    # operator's REPO_ADMIN keys and student (VIEWER, own PRs only) keys are exempt.
    if principal.role == Role.reviewer.value and principal.allowed_repositories is None:
        raise ApiError(
            403,
            "FORBIDDEN",
            "Faculty keys must be limited to the class repositories "
            "(ido users create <login> --role REVIEWER with a repository allowlist).",
        )
    return faculty_overview(
        session,
        principal,
        days=days,
        installation_id=installation_id,
        repository=repository or None,
        batch=batch or None,
    )


def _teaching_principal(session: Session, principal: Principal) -> Principal:
    """Self-serve teams: the faculty view is for team admins and instructors only.
    A `student` gets the self view (own pull requests only); a plain `member` gets
    nothing (in a college team, members would otherwise read every classmate)."""
    from ido.tenancy.service import has_memberships, teaching_repositories

    if principal.allowed_repositories is None or not has_memberships(session, principal.user_id):
        return principal  # operator-managed key: unchanged rules
    user = session.get(User, principal.user_id)
    stored = frozenset((user.allowed_repositories or []) if user else [])
    faculty = stored | frozenset(teaching_repositories(session, principal.user_id))
    if faculty:
        return replace(principal, allowed_repositories=faculty, own_only_repositories=frozenset())
    if principal.own_only_repositories:
        return replace(
            principal,
            allowed_repositories=principal.own_only_repositories,
            own_only_repositories=frozenset(),  # the self view below filters by author id
            scopes=principal.scopes - {Scope.resolve.value},  # -> own pull requests only
        )
    raise ApiError(
        403,
        "FORBIDDEN",
        "The teaching view is for team admins and instructors. Ask a team admin for access.",
    )


@router.get(
    "/teaching/overview",
    response_model=FacultyOut,
    tags=["teaching"],
    summary="Faculty view: students, concepts, repeat mistakes and improvement",
)
def teaching_overview(
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    days: int = DaysQ,
    installation_id: int | None = InstallationQ,
    repository: str | None = RepositoryQ,
    batch: str | None = BatchQ,
) -> FacultyOut:
    data = _overview(session, principal, days, installation_id, repository, batch)
    return FacultyOut.model_validate(data)


@router.get(
    "/teaching/overview/export",
    tags=["teaching"],
    summary="Faculty view as CSV (one row per student and concept)",
    response_class=Response,
    responses={200: {"content": {"text/csv": {}}}},
)
def teaching_export(
    session: Session = Depends(get_session),
    principal: Principal = Depends(READ),
    days: int = DaysQ,
    installation_id: int | None = InstallationQ,
    repository: str | None = RepositoryQ,
    batch: str | None = BatchQ,
) -> Response:
    data = _overview(session, principal, days, installation_id, repository, batch)
    stamp = datetime.now(UTC).strftime("%Y%m%d")
    return Response(
        content=overview_csv(data),
        media_type="text/csv; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="ido-teaching-{stamp}.csv"',
            "Cache-Control": "no-store",
        },
    )

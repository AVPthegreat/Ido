"""/api/v1/teams: self-serve onboarding, teammates, plan and billing (docs/billing.md).

Isolation: a team (tenant) is visible only to its members; any other id answers 404,
so ids cannot be probed. Changing people, the covered repository or billing needs the
team's `admin` role AND a key with the `resolve` scope (a read-only key cannot spend
money). The billing webhooks are unauthenticated by design and trust only a valid
provider signature.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime
from typing import Any, Literal

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse
from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ido.api.deps import get_session
from ido.api.v1.auth import Principal, require
from ido.api.v1.errors import ApiError, ErrorResponse
from ido.api.v1.schemas import ApiModel
from ido.api.v1.views import iso
from ido.billing import service as billing
from ido.billing.plans import (
    covered_repository_ids,
    effective_plan,
    ensure_plans,
    next_period_start,
    reviews_used,
)
from ido.billing.providers import (
    MAX_WEBHOOK_BYTES,
    BillingProvider,
    WebhookRejected,
    get_billing_providers,
    provider_statuses,
)
from ido.db.models import (
    Installation,
    Plan,
    PullRequest,
    Repository,
    Review,
    utcnow_naive,
)
from ido.db.models_billing import Subscription, Tenant, TenantInvite, TenantMember, TenantRole
from ido.db.models_human import Scope, User
from ido.tenancy import service as tenancy

logger = logging.getLogger("ido.api.teams")

READ = require(Scope.read)
WRITE = require(Scope.resolve, write=True)
OPERATOR_WRITE = require(Scope.admin, write=True)

_ERRORS: dict[int | str, dict[str, Any]] = {
    code: {"model": ErrorResponse} for code in (400, 401, 403, 404, 409, 422, 429, 503)
}
router = APIRouter(prefix="/api/v1", responses=_ERRORS, tags=["teams"])


def get_account_lookup() -> tenancy.AccountLookup:
    """GitHub login -> numeric id (public users API). Tests override it with a fake."""
    from ido.api.v1.github_link import lookup_github_account_id

    return lookup_github_account_id


# --- schemas ---------------------------------------------------------------------------------


class PlanOut(ApiModel):
    code: str
    name: str
    reviews_per_month: int
    max_repositories: int | None
    per_seat: bool
    price_inr: float
    price_usd: float


class ChecklistOut(ApiModel):
    app_installed: bool
    repositories_selected: bool
    first_review: bool
    teammates_invited: bool
    done: bool


class UsageOut(ApiModel):
    plan: PlanOut
    state: str  # free | active | grace | lapsed | ending
    seats: int
    reviews_used: int
    review_limit: int
    resets_at: str
    paused: bool
    banner: str | None
    subscription_status: str | None
    subscription_provider: str | None
    current_period_end: str | None
    cancel_at_period_end: bool
    duplicate_subscription: bool
    refund_owed: bool
    can_resume: bool


class MemberOut(ApiModel):
    user_id: int
    login: str
    role: str


class InviteOut(ApiModel):
    id: int
    login: str
    role: str
    expires_at: str | None
    status: str  # open | to_confirm (a former member) | accepted | revoked | expired


class TeamRepoOut(ApiModel):
    id: int
    full_name: str
    is_active: bool
    covered: bool


class ProviderOut(ApiModel):
    name: str
    currency: str
    state: str
    live: bool


class BillingConfigOut(ApiModel):
    configured: bool
    live: bool
    providers: list[ProviderOut]
    plans: list[PlanOut]


class TeamSummary(ApiModel):
    id: int
    name: str
    role: str
    status: str


class TeamList(ApiModel):
    data: list[TeamSummary]
    self_serve: bool


class TeamOut(ApiModel):
    id: int
    name: str
    role: str
    status: str
    installation_status: str
    checklist: ChecklistOut
    usage: UsageOut
    members: list[MemberOut]
    invites: list[InviteOut]
    repositories: list[TeamRepoOut]
    billing: BillingConfigOut


class InviteIn(ApiModel):
    login: str = Field(min_length=1, max_length=40)
    role: Literal["admin", "instructor", "member", "student"] = "member"


class RoleIn(ApiModel):
    role: Literal["admin", "instructor", "member", "student"]


class CoveredIn(ApiModel):
    repository_ids: list[int] = Field(max_length=50)


class CheckoutIn(ApiModel):
    currency: Literal["INR", "USD"]
    seats: int = Field(ge=1, le=10_000)


class SeatsIn(ApiModel):
    seats: int = Field(ge=1, le=10_000)


class CheckoutOut(ApiModel):
    url: str
    provider: str
    test_mode: bool


class OkOut(ApiModel):
    ok: bool
    message: str = ""


# --- helpers ------------------------------------------------------------------------------------


def _team(
    session: Session, principal: Principal, team_id: int, *, admin: bool = False
) -> tuple[Tenant, str]:
    tenant = session.get(Tenant, team_id)
    member = tenancy.membership(session, team_id, principal.user_id) if tenant else None
    if tenant is None or member is None:
        raise ApiError(404, "NOT_FOUND", "Team not found.")
    if admin and member.role != TenantRole.admin.value:
        raise ApiError(403, "FORBIDDEN", "Only a team admin can do this.")
    return tenant, member.role


def _tenancy_error(exc: tenancy.TenancyError | billing.BillingError) -> ApiError:
    return ApiError(exc.status, exc.code, exc.message)


def _plan_out(p: Plan) -> PlanOut:
    return PlanOut(
        code=p.code,
        name=p.name,
        reviews_per_month=p.reviews_per_month,
        max_repositories=p.max_repositories,
        per_seat=p.per_seat,
        price_inr=p.price_inr_paise / 100,
        price_usd=p.price_usd_cents / 100,
    )


def _billing_config(session: Session) -> BillingConfigOut:
    ensure_plans(session)
    statuses = provider_statuses()
    ok = [s for s in statuses if s.state == "ok"]
    plans = session.scalars(select(Plan).where(Plan.is_active.is_(True)).order_by(Plan.code))
    return BillingConfigOut(
        configured=bool(ok),
        live=any(s.live for s in ok),
        providers=[
            ProviderOut(name=s.name, currency=s.currency, state=s.state, live=s.live)
            for s in statuses
        ],
        plans=[_plan_out(p) for p in plans],
    )


def _usage(session: Session, tenant: Tenant) -> UsageOut:
    now = utcnow_naive()
    eff = effective_plan(session, tenant, now)
    used = reviews_used(session, tenant.id, now)
    sub = eff.subscription
    banner: str | None = None
    paused = used >= eff.review_limit
    if paused:
        banner = (
            f"Reviews are paused: this month's {eff.review_limit} reviews on the "
            f"{eff.plan.name} plan are used. They resume on "
            f"{next_period_start(now):%d %b %Y} (UTC). Nothing is charged automatically."
        )
    elif eff.state == "grace":
        banner = (
            "A payment failed. The Team plan stays on for a few days while the provider "
            "retries; update the payment method to keep it."
        )
    elif eff.state == "lapsed":
        banner = "Payment failed and the grace period ended: the team is on the Free plan."
    elif eff.state == "ending" and sub is not None and sub.current_period_end is not None:
        banner = f"The Team plan was cancelled and ends on {sub.current_period_end:%d %b %Y}."
    refund_owed = bool(billing.open_refunds(session, tenant.id))
    if refund_owed:
        banner = (
            "This team was charged for two subscriptions. The extra one was cancelled and "
            "its charge will be refunded; this note stays until the refund is issued."
        )
    duplicate = billing.duplicate_subscriptions(session, tenant.id)
    if duplicate:
        banner = (
            "Two paid subscriptions are active for this team. Cancel one below; "
            "write to support for a refund of the extra charge."
        )
    return UsageOut(
        plan=_plan_out(eff.plan),
        state=eff.state,
        seats=eff.seats,
        reviews_used=used,
        review_limit=eff.review_limit,
        resets_at=iso(next_period_start(now)) or "",
        paused=paused,
        banner=banner,
        subscription_status=sub.status if sub else None,
        subscription_provider=sub.provider if sub else None,
        current_period_end=iso(sub.current_period_end) if sub else None,
        cancel_at_period_end=bool(sub.cancel_at_period_end) if sub else False,
        duplicate_subscription=duplicate,
        refund_owed=refund_owed,
        can_resume=bool(
            sub is not None
            and sub.status in ("active", "past_due")
            and sub.cancel_at_period_end
            and tenant.status == "active"
        ),
    )


def _invite_status(inv: TenantInvite, now: datetime) -> str:
    if inv.needs_confirmation and inv.accepted_at is None and inv.revoked_at is None:
        return "to_confirm" if inv.expires_at > now else "expired"
    if inv.accepted_at is not None:
        return "accepted"
    if inv.revoked_at is not None:
        return "revoked"
    if inv.expires_at <= now:
        return "expired"
    return "open"


def _team_out(session: Session, tenant: Tenant, role: str) -> TeamOut:
    now = utcnow_naive()
    installation = session.get(Installation, tenant.installation_id)
    repos = list(
        session.scalars(
            select(Repository)
            .where(Repository.installation_id == tenant.installation_id)
            .order_by(Repository.id)
        )
    )
    eff = effective_plan(session, tenant, now)
    covered = covered_repository_ids(session, tenant, eff.max_repositories)
    repo_ids = [r.id for r in repos]
    reviewed = bool(
        repo_ids
        and session.scalar(
            select(Review.id)
            .join(PullRequest, PullRequest.id == Review.pull_request_id)
            .where(PullRequest.repository_id.in_(repo_ids))
            .limit(1)
        )
    )
    members = session.execute(
        select(TenantMember.user_id, User.github_username, TenantMember.role)
        .join(User, User.id == TenantMember.user_id)
        .where(TenantMember.tenant_id == tenant.id)
        .order_by(User.github_username)
    ).all()
    invites = list(
        session.scalars(
            select(TenantInvite)
            .where(TenantInvite.tenant_id == tenant.id)
            .order_by(TenantInvite.id.desc())
            .limit(50)
        )
    )
    any_invite = bool(
        session.scalar(
            select(func.count(TenantInvite.id)).where(TenantInvite.tenant_id == tenant.id)
        )
    )
    checklist = ChecklistOut(
        app_installed=installation is not None and installation.status == "active",
        repositories_selected=any(r.is_active for r in repos),
        first_review=reviewed,
        teammates_invited=len(members) > 1 or any_invite,
        done=False,
    )
    checklist.done = all(
        (
            checklist.app_installed,
            checklist.repositories_selected,
            checklist.first_review,
            checklist.teammates_invited,
        )
    )
    is_admin = role == TenantRole.admin.value
    return TeamOut(
        id=tenant.id,
        name=tenant.name,
        role=role,
        status=tenant.status,
        installation_status=installation.status if installation else "removed",
        checklist=checklist,
        usage=_usage(session, tenant),
        members=[MemberOut(user_id=uid, login=login, role=r) for uid, login, r in members],
        # only admins see who was invited (members see the team, not pending invites)
        invites=[
            InviteOut(
                id=i.id,
                login=i.github_login,
                role=i.role,
                expires_at=iso(i.expires_at),
                status=_invite_status(i, now),
            )
            for i in invites
        ]
        if is_admin
        else [],
        repositories=[
            TeamRepoOut(
                id=r.id,
                full_name=r.full_name,
                is_active=r.is_active,
                covered=r.is_active and (covered is None or r.id in covered),
            )
            for r in repos
        ],
        billing=_billing_config(session),
    )


# --- routes ------------------------------------------------------------------------------------


@router.get("/billing/config", response_model=BillingConfigOut, summary="Plans and billing status")
def billing_config(
    session: Session = Depends(get_session), principal: Principal = Depends(READ)
) -> BillingConfigOut:
    out = _billing_config(session)
    session.commit()  # ensure_plans may have seeded the rows
    return out


@router.get("/teams", response_model=TeamList, summary="Teams (self-serve) the caller belongs to")
def list_teams(
    session: Session = Depends(get_session), principal: Principal = Depends(READ)
) -> TeamList:
    from ido.core.config import get_settings

    return TeamList(
        data=[
            TeamSummary(id=t.id, name=t.name, role=role, status=t.status)
            for t, role in tenancy.tenants_of(session, principal.user_id)
        ],
        self_serve=get_settings().self_serve_enabled,
    )


@router.get("/teams/{team_id}", response_model=TeamOut, summary="Onboarding, people, plan")
def get_team(
    team_id: int, session: Session = Depends(get_session), principal: Principal = Depends(READ)
) -> TeamOut:
    tenant, role = _team(session, principal, team_id)
    out = _team_out(session, tenant, role)
    session.commit()
    return out


@router.post("/teams/{team_id}/invites", response_model=InviteOut, status_code=201)
def create_invite(
    team_id: int,
    body: InviteIn,
    session: Session = Depends(get_session),
    principal: Principal = Depends(WRITE),
    lookup: tenancy.AccountLookup = Depends(get_account_lookup),
) -> InviteOut:
    tenant, _ = _team(session, principal, team_id, admin=True)
    inviter = session.get(User, principal.user_id)
    assert inviter is not None
    try:
        invite = tenancy.create_invite(
            session, tenant, inviter=inviter, login=body.login, role=body.role, lookup=lookup
        )
    except tenancy.TenancyError as exc:
        session.rollback()
        raise _tenancy_error(exc) from None
    session.commit()
    return InviteOut(
        id=invite.id,
        login=invite.github_login,
        role=invite.role,
        expires_at=iso(invite.expires_at),
        status="open",
    )


@router.post("/teams/{team_id}/invites/{invite_id}/revoke", response_model=OkOut)
def revoke_invite(
    team_id: int,
    invite_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(WRITE),
) -> OkOut:
    tenant, _ = _team(session, principal, team_id, admin=True)
    try:
        changed = tenancy.revoke_invite(session, tenant, invite_id, actor=principal.actor)
    except tenancy.TenancyError as exc:
        raise _tenancy_error(exc) from None
    session.commit()
    return OkOut(ok=changed)


@router.post("/teams/{team_id}/invites/{invite_id}/confirm", response_model=OkOut)
def confirm_member(
    team_id: int,
    invite_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(WRITE),
) -> OkOut:
    """Bring back a former member after the App was reinstalled (admins only)."""
    tenant, _ = _team(session, principal, team_id, admin=True)
    try:
        tenancy.confirm_former_member(session, tenant, invite_id, actor=principal.actor)
    except tenancy.TenancyError as exc:
        session.rollback()
        raise _tenancy_error(exc) from None
    session.commit()
    return OkOut(ok=True)


@router.post("/teams/{team_id}/members/{user_id}/remove", response_model=OkOut)
def remove_member(
    team_id: int,
    user_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(WRITE),
) -> OkOut:
    tenant, _ = _team(session, principal, team_id, admin=True)
    try:
        tenancy.remove_member(session, tenant, user_id, actor=principal.actor)
    except tenancy.TenancyError as exc:
        session.rollback()
        raise _tenancy_error(exc) from None
    session.commit()
    return OkOut(ok=True)


@router.post("/teams/{team_id}/members/{user_id}/role", response_model=OkOut)
def set_role(
    team_id: int,
    user_id: int,
    body: RoleIn,
    session: Session = Depends(get_session),
    principal: Principal = Depends(WRITE),
) -> OkOut:
    tenant, _ = _team(session, principal, team_id, admin=True)
    try:
        tenancy.set_member_role(session, tenant, user_id, body.role, actor=principal.actor)
    except tenancy.TenancyError as exc:
        session.rollback()
        raise _tenancy_error(exc) from None
    session.commit()
    return OkOut(ok=True)


@router.post("/teams/{team_id}/covered-repositories", response_model=OkOut)
def set_covered(
    team_id: int,
    body: CoveredIn,
    session: Session = Depends(get_session),
    principal: Principal = Depends(WRITE),
) -> OkOut:
    """Free plan: which repositories the plan covers (only this team's own)."""
    tenant, _ = _team(session, principal, team_id, admin=True)
    own = set(
        session.scalars(
            select(Repository.id).where(
                Repository.installation_id == tenant.installation_id,
                Repository.is_active.is_(True),
            )
        )
    )
    wanted = list(dict.fromkeys(body.repository_ids))
    if not set(wanted) <= own:
        raise ApiError(404, "NOT_FOUND", "Repository not found in this team.")
    eff = effective_plan(session, tenant)
    if eff.max_repositories is not None and len(wanted) > eff.max_repositories:
        raise ApiError(
            422,
            "UNPROCESSABLE",
            f"The {eff.plan.name} plan covers {eff.max_repositories} repositories.",
        )
    tenant.covered_repository_ids = wanted
    from ido.audit.service import audit

    audit(
        session,
        actor=principal.actor,
        action="tenant_covered_repositories",
        entity_type="tenant",
        entity_id=tenant.id,
        payload={"repository_ids": wanted},
    )
    session.commit()
    return OkOut(ok=True)


@router.post("/teams/{team_id}/billing/checkout", response_model=CheckoutOut)
def checkout(
    team_id: int,
    body: CheckoutIn,
    session: Session = Depends(get_session),
    principal: Principal = Depends(WRITE),
    providers: dict[str, BillingProvider] = Depends(get_billing_providers),
) -> CheckoutOut:
    tenant, _ = _team(session, principal, team_id, admin=True)
    ensure_plans(session)
    try:
        out = billing.create_checkout(
            session,
            tenant,
            providers,
            currency=body.currency,
            seats=body.seats,
            actor=principal.actor,
        )
    except billing.BillingError as exc:
        session.rollback()
        raise _tenancy_error(exc) from None
    session.commit()
    return CheckoutOut(
        url=out.url, provider=out.provider, test_mode=not providers[out.provider].live
    )


@router.post("/teams/{team_id}/billing/seats", response_model=OkOut)
def change_seats(
    team_id: int,
    body: SeatsIn,
    session: Session = Depends(get_session),
    principal: Principal = Depends(WRITE),
    providers: dict[str, BillingProvider] = Depends(get_billing_providers),
) -> OkOut:
    tenant, _ = _team(session, principal, team_id, admin=True)
    try:
        billing.request_seat_change(
            session, tenant, providers, seats=body.seats, actor=principal.actor
        )
    except billing.BillingError as exc:
        session.rollback()
        raise _tenancy_error(exc) from None
    session.commit()
    return OkOut(ok=True, message="Requested. The new seat count shows once the provider confirms.")


@router.post("/teams/{team_id}/billing/cancel", response_model=OkOut)
def cancel(
    team_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(WRITE),
    providers: dict[str, BillingProvider] = Depends(get_billing_providers),
) -> OkOut:
    tenant, _ = _team(session, principal, team_id, admin=True)
    try:
        billing.request_cancel(session, tenant, providers, actor=principal.actor)
    except billing.BillingError as exc:
        session.rollback()
        raise _tenancy_error(exc) from None
    session.commit()
    return OkOut(
        ok=True,
        message="Cancellation requested. The plan stays on until the end of the paid period.",
    )


class ResumeOutModel(ApiModel):
    ok: bool
    message: str
    url: str | None = None


@router.post("/teams/{team_id}/billing/resume", response_model=ResumeOutModel)
def resume_plan(
    team_id: int,
    session: Session = Depends(get_session),
    principal: Principal = Depends(WRITE),
    providers: dict[str, BillingProvider] = Depends(get_billing_providers),
) -> ResumeOutModel:
    tenant, _ = _team(session, principal, team_id, admin=True)
    try:
        out = billing.resume(session, tenant, providers, actor=principal.actor)
    except billing.BillingError as exc:
        session.rollback()
        raise _tenancy_error(exc) from None
    session.commit()
    return ResumeOutModel(ok=True, message=out.message, url=out.url)


# --- operators: refunds owed (REPO_ADMIN with access to every repository) -------------------


class RefundOut(ApiModel):
    id: int
    team_id: int
    team: str
    provider: str
    subscription_id: str | None
    reason: str
    created_at: str | None


def _operator(principal: Principal) -> None:
    if Scope.admin.value not in principal.scopes or principal.allowed_repositories is not None:
        raise ApiError(403, "FORBIDDEN", "Only an Ido operator can see refunds.")


@router.get("/billing/refunds", response_model=list[RefundOut], summary="Refunds owed (operators)")
def list_refunds(
    session: Session = Depends(get_session), principal: Principal = Depends(READ)
) -> list[RefundOut]:
    _operator(principal)
    out = []
    for r in billing.open_refunds(session):
        t = session.get(Tenant, r.tenant_id)
        sub = session.get(Subscription, r.subscription_id)
        out.append(
            RefundOut(
                id=r.id,
                team_id=r.tenant_id,
                team=t.name if t else "",
                provider=r.provider,
                subscription_id=sub.provider_subscription_id if sub else None,
                reason=r.reason,
                created_at=iso(r.created_at),
            )
        )
    return out


class HandledIn(ApiModel):
    note: str = Field(default="", max_length=500)


@router.post("/billing/refunds/{refund_id}/handled", response_model=OkOut)
def refund_handled(
    refund_id: int,
    body: HandledIn,
    session: Session = Depends(get_session),
    principal: Principal = Depends(OPERATOR_WRITE),
) -> OkOut:
    _operator(principal)
    try:
        billing.mark_refund_handled(session, refund_id, actor=principal.actor, note=body.note)
    except billing.BillingError as exc:
        raise _tenancy_error(exc) from None
    session.commit()
    return OkOut(ok=True)


# --- provider webhooks (no API key: the provider's signature is the authentication) -------------


@router.post(
    "/webhooks/billing/{provider_name}",
    response_model=None,
    tags=["webhooks"],
    summary="Razorpay / Stripe subscription webhooks (signature-verified, idempotent)",
)
async def billing_webhook(
    provider_name: str,
    request: Request,
    session: Session = Depends(get_session),
    providers: dict[str, BillingProvider] = Depends(get_billing_providers),
) -> JSONResponse:
    provider = providers.get(provider_name)
    if provider is None:
        # billing off for this provider (no keys, or live keys without IDO_BILLING_LIVE)
        return JSONResponse(status_code=404, content={"error": "not found"})
    length = request.headers.get("content-length", "")
    if length and (not length.isdigit() or int(length) > MAX_WEBHOOK_BYTES):
        return JSONResponse(status_code=413, content={"error": "too large"})
    raw = await request.body()
    if len(raw) > MAX_WEBHOOK_BYTES:
        return JSONResponse(status_code=413, content={"error": "too large"})
    try:
        event = provider.verify_and_parse(raw, request.headers, utcnow_naive())
    except WebhookRejected as exc:
        logger.warning("billing webhook %s refused: %s", provider_name, exc.reason)
        return JSONResponse(status_code=exc.status, content={"error": exc.reason})
    result = billing.apply_event(
        session, provider_name, event, hashlib.sha256(raw).hexdigest(), providers
    )
    session.commit()
    if result == "unknown_subscription":
        # not stored: the provider retries (e.g. Stripe sends subscription events before
        # checkout.session.completed links the checkout)
        return JSONResponse(status_code=409, content={"status": result})
    return JSONResponse(status_code=200, content={"status": result})

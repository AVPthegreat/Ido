"""Self-serve teams: tenant creation on install, membership, invites.

Rules (docs/security.md section 7):
  - A tenant is created only from a SIGNED `installation.created` webhook, never
    from the browser install callback (its installation id is untrusted).
  - The installer becomes the admin by GitHub's numeric account id (the webhook's
    `sender.id`), never by login. If another Ido user already holds that login
    without that id, nobody is made admin (an operator decides; audited).
  - An invite is bound, when it is made, to the numeric id GitHub reports for the
    login. It is accepted only by a sign-in with that id, so a renamed login that
    someone else re-registered gets nothing.
  - People created here get the REVIEWER role (read + resolve) and an EMPTY
    repository allowlist: they see exactly their tenants' repositories, computed
    per request (`member_repositories`). Self-serve never grants REPO_ADMIN, whose
    `admin` scope is the operator's.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import get_settings
from ido.db.models import Installation, Repository, utcnow_naive
from ido.db.models_billing import (
    TEACHING_ROLES,
    TENANT_ROLES,
    Tenant,
    TenantInvite,
    TenantMember,
    TenantRole,
)
from ido.db.models_human import Role, User

logger = logging.getLogger("ido.tenancy")

ACTOR = "ido-api"
MAX_PENDING_INVITES = 50  # per tenant: an admin key cannot flood the table


class TenancyError(Exception):
    """A plain-English reason shown to the admin (no internals)."""

    def __init__(self, message: str, *, status: int = 400, code: str = "VALIDATION_ERROR"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code


# --- reads ------------------------------------------------------------------------------


def tenant_for_installation(session: Session, installation_pk: int) -> Tenant | None:
    return session.scalar(select(Tenant).where(Tenant.installation_id == installation_pk))


def membership(session: Session, tenant_id: int, user_id: int) -> TenantMember | None:
    return session.scalar(
        select(TenantMember).where(
            TenantMember.tenant_id == tenant_id, TenantMember.user_id == user_id
        )
    )


def member_repositories(session: Session, user_id: int) -> set[str]:
    """Full names of every repository of every installation the user's tenants own."""
    full, student = repositories_by_access(session, user_id)
    return full | student


def repositories_by_access(session: Session, user_id: int) -> tuple[set[str], set[str]]:
    """(repositories seen in full, repositories where only the user's OWN pull requests
    are visible because their role in that team is `student`)."""
    full: set[str] = set()
    student: set[str] = set()
    for name, role in session.execute(
        select(Repository.full_name, TenantMember.role)
        .join(Tenant, Tenant.installation_id == Repository.installation_id)
        .join(TenantMember, TenantMember.tenant_id == Tenant.id)
        .where(TenantMember.user_id == user_id)
    ).all():
        (student if role == TenantRole.student.value else full).add(name)
    return full, student - full


def teaching_repositories(session: Session, user_id: int) -> set[str]:
    """Repositories whose teaching (faculty) view the user may open: teams where they
    are admin or instructor."""
    return set(
        session.scalars(
            select(Repository.full_name)
            .join(Tenant, Tenant.installation_id == Repository.installation_id)
            .join(TenantMember, TenantMember.tenant_id == Tenant.id)
            .where(
                TenantMember.user_id == user_id,
                TenantMember.role.in_(TEACHING_ROLES),
            )
        )
    )


def has_memberships(session: Session, user_id: int) -> bool:
    return (
        session.scalar(select(TenantMember.id).where(TenantMember.user_id == user_id).limit(1))
        is not None
    )


def tenants_of(session: Session, user_id: int) -> list[tuple[Tenant, str]]:
    return [
        (t, role)
        for t, role in session.execute(
            select(Tenant, TenantMember.role)
            .join(TenantMember, TenantMember.tenant_id == Tenant.id)
            .where(TenantMember.user_id == user_id)
            .order_by(Tenant.id)
        ).all()
    ]


# --- installation lifecycle ---------------------------------------------------------------


def _user_for_github_account(session: Session, login: str, github_id: int) -> User | None:
    """The Ido user for this GitHub account, created if new; None on a login conflict."""
    user = session.scalar(select(User).where(User.github_id == github_id))
    if user is not None:
        return user
    clash = session.scalar(select(User).where(func.lower(User.github_username) == login.lower()))
    if clash is not None:
        return None  # someone holds this login without this id: never merge them
    user = User(
        github_username=login,
        role=Role.reviewer.value,
        allowed_repositories=[],  # tenant-scoped: sees only its tenants' repositories
        github_id=github_id,
    )
    session.add(user)
    session.flush()
    return user


def on_installation_created(
    session: Session, installation: Installation, payload: dict
) -> dict[str, Any] | None:
    """Create the tenant + its first admin. Caller commits. None when self-serve is off."""
    if not get_settings().self_serve_enabled:
        return None
    existing = tenant_for_installation(session, installation.id)
    if existing is not None:
        return {"tenant_id": existing.id, "created": False}
    account = (payload.get("installation") or {}).get("account") or {}
    account_id = account.get("id") if isinstance(account.get("id"), int) else None
    sender = payload.get("sender") or {}
    sender_id = sender.get("id")
    previous = (
        session.scalar(select(Tenant).where(Tenant.github_account_id == account_id))
        if account_id is not None
        else None
    )
    if previous is not None:
        return _reattach(session, previous, installation, sender_id, sender)
    tenant = Tenant(
        installation_id=installation.id,
        name=installation.account_login,
        github_account_id=account_id,
        created_by_github_id=sender_id if isinstance(sender_id, int) else None,
    )
    session.add(tenant)
    session.flush()
    admin = _installer(session, sender)
    if admin is not None:
        session.add(TenantMember(tenant_id=tenant.id, user_id=admin.id, role=TenantRole.admin))
        session.flush()
    audit(
        session,
        actor=ACTOR,
        action="tenant_created" if admin is not None else "tenant_created_without_admin",
        entity_type="tenant",
        entity_id=tenant.id,
        payload={
            "github_installation_id": installation.installation_id,
            "account": installation.account_login,
            "admin_github_id": sender_id if admin is not None else None,
            "admin_login": admin.github_username if admin is not None else None,
            "reason": None if admin is not None else "installer login held by another user",
        },
    )
    return {"tenant_id": tenant.id, "created": True, "admin": admin is not None}


def _installer(session: Session, sender: dict) -> User | None:
    sender_id, sender_login = sender.get("id"), sender.get("login")
    if (
        isinstance(sender_id, int)
        and sender_id > 0
        and isinstance(sender_login, str)
        and sender_login
        and sender.get("type", "User") == "User"
    ):
        return _user_for_github_account(session, sender_login, sender_id)
    return None


def _reattach(
    session: Session,
    tenant: Tenant,
    installation: Installation,
    sender_id: Any,
    sender: dict,
) -> dict[str, Any]:
    """The same GitHub account installed the App again (a new installation id): the
    team comes back with this month's usage and its subscription. People do NOT come
    back on their own (they may have left): only the installer returns, as admin; every
    former member becomes an invite a current admin must confirm, and open invites
    made before the uninstall are revoked."""
    now = utcnow_naive()
    old_installation = tenant.installation_id
    tenant.installation_id = installation.id
    tenant.status = "active"
    tenant.name = installation.account_login
    admin = _installer(session, sender)
    for inv in session.scalars(
        select(TenantInvite).where(
            TenantInvite.tenant_id == tenant.id,
            TenantInvite.accepted_at.is_(None),
            TenantInvite.revoked_at.is_(None),
        )
    ):
        inv.revoked_at = now
    former: list[str] = []
    for member, user in session.execute(
        select(TenantMember, User)
        .join(User, User.id == TenantMember.user_id)
        .where(TenantMember.tenant_id == tenant.id)
    ).all():
        if admin is not None and user.id == admin.id:
            member.role = TenantRole.admin.value
            continue
        session.delete(member)
        if user.github_id is not None:
            session.add(
                TenantInvite(
                    tenant_id=tenant.id,
                    github_login=user.github_username,
                    github_id=user.github_id,
                    role=member.role,
                    invited_by_user_id=None,
                    created_at=now,
                    expires_at=now + timedelta(days=max(1, min(get_settings().invite_days, 90))),
                    needs_confirmation=True,
                )
            )
        former.append(user.github_username)
    session.flush()
    if admin is not None and membership(session, tenant.id, admin.id) is None:
        # installing on an account needs owner rights on it, so the installer is an admin
        session.add(TenantMember(tenant_id=tenant.id, user_id=admin.id, role=TenantRole.admin))
    session.flush()
    audit(
        session,
        actor=ACTOR,
        action="tenant_reattached",
        entity_type="tenant",
        entity_id=tenant.id,
        payload={
            "github_installation_id": installation.installation_id,
            "previous_installation_row": old_installation,
            "installer_github_id": sender_id if isinstance(sender_id, int) else None,
            "former_members_to_confirm": former,
        },
    )
    return {"tenant_id": tenant.id, "created": False, "reattached": True}


def confirm_former_member(
    session: Session, tenant: Tenant, invite_id: int, *, actor: str
) -> TenantMember:
    """An admin brings a former member back (after a reinstall)."""
    invite = session.get(TenantInvite, invite_id)
    now = utcnow_naive()
    if (
        invite is None
        or invite.tenant_id != tenant.id
        or not invite.needs_confirmation
        or invite.accepted_at is not None
        or invite.revoked_at is not None
        or invite.expires_at <= now
    ):
        raise TenancyError("Nothing to confirm.", status=404, code="NOT_FOUND")
    user = session.scalar(select(User).where(User.github_id == invite.github_id))
    if user is None or not user.is_active:
        raise TenancyError("That account no longer exists in Ido.", status=409, code="CONFLICT")
    member = membership(session, tenant.id, user.id)
    if member is None:
        member = TenantMember(tenant_id=tenant.id, user_id=user.id, role=invite.role)
        session.add(member)
    invite.needs_confirmation = False
    invite.accepted_at = now
    invite.accepted_user_id = user.id
    audit(
        session,
        actor=actor,
        action="tenant_member_confirmed",
        entity_type="tenant",
        entity_id=tenant.id,
        payload={"invite_id": invite.id, "login": user.github_username, "role": invite.role},
    )
    session.flush()
    return member


def on_installation_removed(session: Session, installation: Installation) -> Tenant | None:
    tenant = tenant_for_installation(session, installation.id)
    if tenant is None or tenant.status == "removed":
        return tenant
    tenant.status = "removed"
    audit(
        session,
        actor=ACTOR,
        action="tenant_removed",
        entity_type="tenant",
        entity_id=tenant.id,
        payload={"github_installation_id": installation.installation_id},
    )
    return tenant


# --- invites ----------------------------------------------------------------------------------

AccountLookup = Callable[[str], int]


def create_invite(
    session: Session,
    tenant: Tenant,
    *,
    inviter: User,
    login: str,
    role: str,
    lookup: AccountLookup,
) -> TenantInvite:
    """Invite a GitHub login; its numeric id is looked up NOW and the invite is bound to it."""
    from ido.api.v1.github_link import GitHubLinkError, valid_login

    login = login.strip().lstrip("@")
    if not valid_login(login):
        raise TenancyError(f"{login!r} is not a valid GitHub login.")
    if role not in TENANT_ROLES:
        raise TenancyError("Role must be admin, instructor, member or student.")
    if tenant.status != "active":
        raise TenancyError("This team's GitHub App was uninstalled.", status=409, code="CONFLICT")
    now = utcnow_naive()
    pending = session.scalar(
        select(func.count(TenantInvite.id)).where(
            TenantInvite.tenant_id == tenant.id,
            TenantInvite.accepted_at.is_(None),
            TenantInvite.revoked_at.is_(None),
            TenantInvite.expires_at > now,
        )
    )
    if (pending or 0) >= MAX_PENDING_INVITES:
        raise TenancyError(
            f"This team already has {MAX_PENDING_INVITES} open invites. Revoke some first.",
            status=409,
            code="CONFLICT",
        )
    try:
        github_id = lookup(login)
    except GitHubLinkError as exc:
        raise TenancyError(
            f"Could not invite {login}: {exc}.", status=422, code="UNPROCESSABLE"
        ) from None
    existing_user = session.scalar(select(User).where(User.github_id == github_id))
    if existing_user is not None and membership(session, tenant.id, existing_user.id):
        raise TenancyError(f"{login} is already in this team.", status=409, code="CONFLICT")
    # one open invite per account per team: a new one replaces the old
    for old in session.scalars(
        select(TenantInvite).where(
            TenantInvite.tenant_id == tenant.id,
            TenantInvite.github_id == github_id,
            TenantInvite.accepted_at.is_(None),
            TenantInvite.revoked_at.is_(None),
        )
    ):
        old.revoked_at = now
    invite = TenantInvite(
        tenant_id=tenant.id,
        github_login=login,
        github_id=github_id,
        role=role,
        invited_by_user_id=inviter.id,
        created_at=now,
        expires_at=now + timedelta(days=max(1, min(get_settings().invite_days, 90))),
    )
    session.add(invite)
    session.flush()
    audit(
        session,
        actor=f"user:{inviter.github_username}",
        action="tenant_invite_created",
        entity_type="tenant",
        entity_id=tenant.id,
        payload={"login": login, "github_id": github_id, "role": role, "invite_id": invite.id},
    )
    return invite


def revoke_invite(session: Session, tenant: Tenant, invite_id: int, *, actor: str) -> bool:
    invite = session.get(TenantInvite, invite_id)
    if invite is None or invite.tenant_id != tenant.id:
        raise TenancyError("Invite not found.", status=404, code="NOT_FOUND")
    if invite.accepted_at is not None or invite.revoked_at is not None:
        return False
    invite.revoked_at = utcnow_naive()
    audit(
        session,
        actor=actor,
        action="tenant_invite_revoked",
        entity_type="tenant",
        entity_id=tenant.id,
        payload={"invite_id": invite.id, "login": invite.github_login},
    )
    return True


def _open_invites_for(session: Session, github_id: int) -> list[TenantInvite]:
    now = utcnow_naive()
    return list(
        session.scalars(
            select(TenantInvite)
            .join(Tenant, Tenant.id == TenantInvite.tenant_id)
            .where(
                TenantInvite.github_id == github_id,
                TenantInvite.accepted_at.is_(None),
                TenantInvite.revoked_at.is_(None),
                TenantInvite.expires_at > now,
                TenantInvite.needs_confirmation.is_(False),
                Tenant.status == "active",
            )
            .order_by(TenantInvite.id)
        )
    )


def user_from_invites(session: Session, login: str, github_id: int) -> User | None:
    """At a GitHub sign-in by an account with no Ido user: create one if (and only if)
    an open invite is bound to this numeric id. The caller has already refused when
    another user holds the login."""
    if not _open_invites_for(session, github_id):
        return None
    return _user_for_github_account(session, login, github_id)


def accept_invites(session: Session, user: User, github_id: int) -> list[int]:
    """Turn every open invite bound to `github_id` into a membership. Caller commits."""
    if user.github_id != github_id:
        return []
    joined: list[int] = []
    now = utcnow_naive()
    for invite in _open_invites_for(session, github_id):
        member = membership(session, invite.tenant_id, user.id)
        if member is None:
            session.add(TenantMember(tenant_id=invite.tenant_id, user_id=user.id, role=invite.role))
        elif invite.role == TenantRole.admin.value:
            member.role = TenantRole.admin.value
        invite.accepted_at = now
        invite.accepted_user_id = user.id
        joined.append(invite.tenant_id)
        audit(
            session,
            actor=f"user:{user.github_username}",
            action="tenant_invite_accepted",
            entity_type="tenant",
            entity_id=invite.tenant_id,
            payload={"invite_id": invite.id, "role": invite.role, "github_id": github_id},
        )
    session.flush()
    return joined


# --- members ------------------------------------------------------------------------------------


def _admins(session: Session, tenant_id: int) -> int:
    return int(
        session.scalar(
            select(func.count(TenantMember.id)).where(
                TenantMember.tenant_id == tenant_id,
                TenantMember.role == TenantRole.admin.value,
            )
        )
        or 0
    )


def remove_member(session: Session, tenant: Tenant, user_id: int, *, actor: str) -> None:
    member = membership(session, tenant.id, user_id)
    if member is None:
        raise TenancyError("Member not found.", status=404, code="NOT_FOUND")
    if member.role == TenantRole.admin.value and _admins(session, tenant.id) <= 1:
        raise TenancyError(
            "A team needs at least one admin. Make someone else admin first.",
            status=409,
            code="CONFLICT",
        )
    session.delete(member)
    audit(
        session,
        actor=actor,
        action="tenant_member_removed",
        entity_type="tenant",
        entity_id=tenant.id,
        payload={"user_id": user_id},
    )
    session.flush()


def set_member_role(
    session: Session, tenant: Tenant, user_id: int, role: str, *, actor: str
) -> None:
    if role not in TENANT_ROLES:
        raise TenancyError("Role must be admin, instructor, member or student.")
    member = membership(session, tenant.id, user_id)
    if member is None:
        raise TenancyError("Member not found.", status=404, code="NOT_FOUND")
    if (
        member.role == TenantRole.admin.value
        and role != TenantRole.admin.value
        and _admins(session, tenant.id) <= 1
    ):
        raise TenancyError(
            "A team needs at least one admin. Make someone else admin first.",
            status=409,
            code="CONFLICT",
        )
    member.role = role
    audit(
        session,
        actor=actor,
        action="tenant_member_role_changed",
        entity_type="tenant",
        entity_id=tenant.id,
        payload={"user_id": user_id, "role": role},
    )
    session.flush()

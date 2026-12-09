"""API-key authentication + RBAC for /api/v1 (spec: Security Design, API Security).

Keys look like `ido_<prefix>_<secret>`:
  - prefix: 10 random chars, stored in clear, used only to find the row
  - secret: 32 random bytes (256 bits), never stored
  - stored: SHA-256 of the whole token. A fast hash is right here (unlike
    passwords): the token has full entropy, so offline guessing is hopeless,
    and verification stays O(1) per request. Compared in constant time.

Authorization = role scopes (REPO_ADMIN / REVIEWER / VIEWER) intersected
with the key's own scopes, plus an optional per-user repository allowlist
(tenant isolation: a key for repo A never sees repo B).
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import string
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from fastapi import Depends, Request
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ido.api.deps import get_session
from ido.api.v1.errors import ApiError
from ido.api.v1.ratelimit import client_ip, limiter
from ido.core.config import get_settings
from ido.db.models_human import ROLE_SCOPES, ApiKey, Role, Scope, User

TOKEN_PREFIX = "ido_"
_PREFIX_ALPHABET = string.ascii_lowercase + string.digits
_LAST_USED_GRANULARITY = timedelta(minutes=1)


def _naive_utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def generate_token() -> tuple[str, str]:
    """(full_token, prefix). The full token is shown once and never stored."""
    prefix = "".join(secrets.choice(_PREFIX_ALPHABET) for _ in range(10))
    return f"{TOKEN_PREFIX}{prefix}_{secrets.token_urlsafe(32)}", prefix


def _parse_prefix(token: str) -> str | None:
    if not token.startswith(TOKEN_PREFIX):
        return None
    rest = token[len(TOKEN_PREFIX) :]
    prefix, sep, secret = rest.partition("_")
    if not sep or len(prefix) != 10 or len(secret) < 20:
        return None
    return prefix


@dataclass(frozen=True)
class Principal:
    user_id: int
    login: str
    role: str
    scopes: frozenset[str]
    allowed_repositories: frozenset[str] | None  # None = all repositories
    key_prefix: str
    # Self-serve `student` role: in these repositories only pull requests whose author
    # has this GitHub numeric id are visible (ido.tenancy).
    own_only_repositories: frozenset[str] = frozenset()
    github_id: int | None = None

    @property
    def actor(self) -> str:
        return f"user:{self.login}"

    def can_see(self, repo_full_name: str) -> bool:
        return self.allowed_repositories is None or repo_full_name in self.allowed_repositories

    def can_see_pr(self, repo_full_name: str, author_github_id: int | None) -> bool:
        if not self.can_see(repo_full_name):
            return False
        if repo_full_name in self.own_only_repositories:
            return self.github_id is not None and author_github_id == self.github_id
        return True


# --- administration (CLI + tests) ---------------------------------------------


def create_user(
    session: Session,
    login: str,
    role: str = Role.viewer.value,
    allowed_repositories: Iterable[str] | None = None,
) -> User:
    role = Role(role.upper()).value
    # case-insensitive, like GitHub logins (a unique index on lower(github_username))
    user = session.scalar(select(User).where(func.lower(User.github_username) == login.lower()))
    repos = sorted(set(allowed_repositories)) if allowed_repositories is not None else None
    if user is None:
        user = User(github_username=login, role=role, allowed_repositories=repos)
        session.add(user)
    else:
        user.role = role
        user.allowed_repositories = repos
        user.is_active = True
    session.flush()
    return user


def create_api_key(
    session: Session,
    user: User,
    *,
    name: str = "",
    scopes: Iterable[str] | None = None,
    expires_in_days: int | None = None,
) -> tuple[ApiKey, str]:
    """Create a key; returns (row, plaintext token). Scopes default to the role's."""
    role_scopes = ROLE_SCOPES[user.role]
    wanted = set(scopes) if scopes is not None else set(role_scopes)
    unknown = wanted - {s.value for s in Scope}
    if unknown:
        raise ValueError(f"unknown scopes: {sorted(unknown)}")
    if not wanted <= role_scopes:
        raise ValueError(f"role {user.role} cannot hold scopes {sorted(wanted - role_scopes)}")
    token, prefix = generate_token()
    key = ApiKey(
        user_id=user.id,
        name=name,
        prefix=prefix,
        key_hash=hash_token(token),
        scopes=sorted(wanted),
        expires_at=(_naive_utc() + timedelta(days=expires_in_days)) if expires_in_days else None,
    )
    session.add(key)
    session.flush()
    return key, token


def revoke_api_key(session: Session, prefix: str) -> bool:
    key = session.scalar(select(ApiKey).where(ApiKey.prefix == prefix))
    if key is None or key.revoked_at is not None:
        return False
    key.revoked_at = _naive_utc()
    session.flush()
    return True


# --- request-time dependencies --------------------------------------------------


def _client_ip(request: Request) -> str:
    return client_ip(request)  # socket peer, or IDO_API_TRUSTED_IP_HEADER when set


def _fail(request: Request, message: str) -> ApiError:
    """Count an auth failure per IP (slows key guessing) and build the 401."""
    limit = get_settings().api_auth_failures_per_minute
    retry = limiter.hit(f"authfail:{_client_ip(request)}", limit)
    if retry is not None:
        return ApiError(
            429,
            "RATE_LIMITED",
            "Too many failed sign-in attempts. Try again shortly.",
            {"Retry-After": str(int(retry) + 1)},
        )
    return ApiError(401, "UNAUTHENTICATED", message, {"WWW-Authenticate": "Bearer"})


def authenticate(request: Request, session: Session = Depends(get_session)) -> Principal:
    header = request.headers.get("authorization", "")
    if not header.startswith("Bearer "):
        raise _fail(request, "Missing API key. Send 'Authorization: Bearer <key>'.")
    token = header[len("Bearer ") :].strip()
    prefix = _parse_prefix(token)
    key = session.scalar(select(ApiKey).where(ApiKey.prefix == prefix)) if prefix else None
    # Hash even when the prefix is unknown, so timing does not reveal valid prefixes.
    supplied = hash_token(token)
    if key is None or not hmac.compare_digest(supplied, key.key_hash):
        raise _fail(request, "Invalid API key.")
    now = _naive_utc()
    if key.revoked_at is not None:
        raise _fail(request, "This API key has been revoked.")
    if key.expires_at is not None and key.expires_at <= now:
        raise _fail(request, "This API key has expired.")
    user = session.get(User, key.user_id)
    if user is None or not user.is_active:
        raise _fail(request, "This account is disabled.")

    retry = limiter.hit(f"key:{key.prefix}", get_settings().api_rate_limit_per_minute)
    if retry is not None:
        raise ApiError(
            429,
            "RATE_LIMITED",
            "Rate limit exceeded for this API key.",
            {"Retry-After": str(int(retry) + 1)},
        )

    if key.last_used_at is None or now - key.last_used_at > _LAST_USED_GRANULARITY:
        key.last_used_at = now
        session.commit()

    scopes = frozenset(key.scopes or []) & ROLE_SCOPES.get(user.role, frozenset())
    allowed: frozenset[str] | None = None
    own_only: frozenset[str] = frozenset()
    if user.allowed_repositories is not None:
        # Self-serve team members (empty stored list) see exactly their teams'
        # repositories, computed now, so removal from a team applies at once.
        from ido.tenancy.service import repositories_by_access

        full, student = repositories_by_access(session, user.id)
        stored = frozenset(user.allowed_repositories)
        allowed = stored | full | student
        own_only = frozenset(student - stored)
    principal = Principal(
        user_id=user.id,
        login=user.github_username,
        role=user.role,
        scopes=scopes,
        allowed_repositories=allowed,
        key_prefix=key.prefix,
        own_only_repositories=own_only,
        github_id=user.github_id,
    )
    request.state.principal = principal
    return principal


def require(scope: Scope, *, write: bool = False) -> Callable[..., Principal]:
    """Dependency factory: authenticated + holds `scope` (+ write-rate limit)."""

    def _dep(request: Request, principal: Principal = Depends(authenticate)) -> Principal:
        if scope.value not in principal.scopes:
            raise ApiError(
                403,
                "INSUFFICIENT_SCOPE",
                f"This API key lacks the '{scope.value}' scope (role {principal.role}).",
            )
        if write:
            retry = limiter.hit(
                f"write:{principal.key_prefix}", get_settings().api_write_rate_limit_per_minute
            )
            if retry is not None:
                raise ApiError(
                    429,
                    "RATE_LIMITED",
                    "Too many changes in a short time. Try again shortly.",
                    {"Retry-After": str(int(retry) + 1)},
                )
        return principal

    return _dep

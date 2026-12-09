""" "Sign in with GitHub" for the dashboard (OAuth web flow + PKCE).

Flow (all under /api/v1/auth):
  GET  /methods          which sign-in methods are on (the dashboard hides the button when off)
  GET  /github/start     ?binding=S256(v); new single-use `state` + PKCE + a browser nonce
                         (HttpOnly cookie); 302 to GitHub's authorize page
  GET  /github/callback  checks state (exists, unused, unexpired, same browser), exchanges the
                         code, reads the GitHub login + numeric id, revokes GitHub's token and
                         forgets it, then 302s to the dashboard with a one-time exchange code
                         in the URL fragment (never a credential)
  POST /github/exchange  one-time code (2 minutes) + v -> a short-lived Ido session key, the same
                         `ido_<prefix>_<secret>` bearer mechanism the API-key sign-in uses
  POST /sign-out         revokes the calling key if it is a GitHub session key

No self-registration: a person signs in only as the active Ido user whose linked GitHub
account id (`users.github_id`, set by an admin with `ido users create` / `ido users
bind-github`) matches theirs, with that user's role. The login alone never decides it (a
renamed GitHub name can be registered by someone else). /start takes the S256 of a value
the dashboard keeps in sessionStorage and /exchange needs the value, so a code sent to
someone else's browser is useless (login CSRF). Every redirect target comes from
configuration, never from the request.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from urllib.parse import urlencode, urlsplit

import httpx
from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse
from pydantic import Field
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session

from ido.api.deps import get_session
from ido.api.v1.auth import Principal, _fail, authenticate, create_api_key
from ido.api.v1.errors import ApiError
from ido.api.v1.ratelimit import client_ip, limiter
from ido.api.v1.schemas import ApiModel
from ido.audit.service import audit
from ido.core.config import Settings, get_settings
from ido.db.models_human import ApiKey, OAuthLogin, User
from ido.tenancy import service as tenancy

logger = logging.getLogger("ido.api.oauth")

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])

GITHUB_AUTHORIZE_URL = "https://github.com/login/oauth/authorize"
GITHUB_TOKEN_URL = "https://github.com/login/oauth/access_token"
GITHUB_API_URL = "https://api.github.com"

SESSION_KEY_NAME = "session:github-oauth"
COOKIE_NAME = "ido_oauth_browser"
COOKIE_PATH = "/api/v1/auth/github"
STATE_TTL = timedelta(minutes=10)
EXCHANGE_TTL = timedelta(minutes=2)
_ROW_RETENTION = timedelta(days=1)

# Fixed reasons the dashboard turns into messages. Nothing else ever reaches the URL.
ERR_DENIED = "denied"  # the person pressed Cancel on GitHub
ERR_INVALID = "invalid"  # missing/unknown/expired/used state, or another browser
ERR_GITHUB = "github_failed"  # GitHub did not answer as expected
ERR_NOT_ALLOWED = "not_allowed"  # no active Ido user for this GitHub login
ERR_MISMATCH = "account_mismatch"  # the login is linked to a different GitHub account
ERR_NOT_LINKED = "not_linked"  # the Ido user exists but no GitHub account id is linked yet
_BINDING_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")  # base64url SHA-256, no padding


def _naive_utc() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


# --- configuration ------------------------------------------------------------------------


@dataclass(frozen=True)
class OAuthConfig:
    client_id: str
    client_secret: str
    callback_url: str
    dashboard_url: str
    session_hours: int

    @property
    def secure_cookie(self) -> bool:
        return self.callback_url.startswith("https://")


def _valid_dashboard_url(url: str) -> bool:
    if url.startswith("/") and not url.startswith("//") and "\\" not in url:
        return True
    parts = urlsplit(url)
    return parts.scheme in ("https", "http") and bool(parts.netloc) and "\\" not in url


def oauth_config(settings: Settings | None = None) -> OAuthConfig | None:
    """The GitHub sign-in config, or None when it is off (or misconfigured)."""
    s = settings or get_settings()
    if not (
        s.github_oauth_client_id and s.github_oauth_client_secret and s.github_oauth_callback_url
    ):
        return None
    if not s.github_oauth_callback_url.startswith(("https://", "http://")):
        logger.warning("GitHub sign-in off: IDO_GITHUB_OAUTH_CALLBACK_URL is not an http(s) URL")
        return None
    dashboard = s.github_oauth_dashboard_url.strip() or "/dashboard"
    if not _valid_dashboard_url(dashboard):
        logger.warning("GitHub sign-in off: IDO_GITHUB_OAUTH_DASHBOARD_URL is not a path or URL")
        return None
    return OAuthConfig(
        client_id=s.github_oauth_client_id,
        client_secret=s.github_oauth_client_secret,
        callback_url=s.github_oauth_callback_url,
        dashboard_url=dashboard.split("#", 1)[0],
        session_hours=min(max(s.github_oauth_session_hours, 1), 168),
    )


def _require_config() -> OAuthConfig:
    cfg = oauth_config()
    if cfg is None:
        raise ApiError(404, "NOT_FOUND", "Not found.")
    return cfg


# --- the GitHub side (faked in tests; never the network there) -----------------------------


@dataclass(frozen=True)
class GitHubIdentity:
    login: str
    id: int


class GitHubOAuthError(Exception):
    """GitHub refused or answered unexpectedly. Messages never carry tokens."""


class GitHubOAuthClient(Protocol):
    def exchange_code(self, cfg: OAuthConfig, code: str, code_verifier: str) -> str: ...

    def fetch_identity(self, access_token: str) -> GitHubIdentity: ...

    def revoke_token(self, cfg: OAuthConfig, access_token: str) -> None: ...


class HttpGitHubOAuthClient:
    def __init__(self, timeout: float = 10.0) -> None:
        self.timeout = timeout

    def exchange_code(self, cfg: OAuthConfig, code: str, code_verifier: str) -> str:
        try:
            resp = httpx.post(
                GITHUB_TOKEN_URL,
                data={
                    "client_id": cfg.client_id,
                    "client_secret": cfg.client_secret,
                    "code": code,
                    "redirect_uri": cfg.callback_url,
                    "code_verifier": code_verifier,
                },
                headers={"Accept": "application/json"},
                timeout=self.timeout,
            )
            body = resp.json() if resp.status_code == 200 else {}
        except (httpx.HTTPError, ValueError) as exc:
            raise GitHubOAuthError(f"token exchange failed: {type(exc).__name__}") from None
        token = body.get("access_token") if isinstance(body, dict) else None
        if not isinstance(token, str) or not token:
            err = body.get("error") if isinstance(body, dict) else None
            raise GitHubOAuthError(f"token exchange refused: {err or resp.status_code}")
        return token

    def fetch_identity(self, access_token: str) -> GitHubIdentity:
        try:
            resp = httpx.get(
                f"{GITHUB_API_URL}/user",
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": "2022-11-28",
                },
                timeout=self.timeout,
            )
            body = resp.json() if resp.status_code == 200 else {}
        except (httpx.HTTPError, ValueError) as exc:
            raise GitHubOAuthError(f"user lookup failed: {type(exc).__name__}") from None
        login = body.get("login") if isinstance(body, dict) else None
        uid = body.get("id") if isinstance(body, dict) else None
        if not isinstance(login, str) or not login or not isinstance(uid, int):
            raise GitHubOAuthError(f"user lookup refused: {resp.status_code}")
        return GitHubIdentity(login=login, id=uid)

    def revoke_token(self, cfg: OAuthConfig, access_token: str) -> None:
        """Best effort: Ido only needed the token to read the login."""
        try:
            httpx.request(
                "DELETE",
                f"{GITHUB_API_URL}/applications/{cfg.client_id}/token",
                auth=(cfg.client_id, cfg.client_secret),
                json={"access_token": access_token},
                headers={"Accept": "application/vnd.github+json"},
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            logger.info(
                "GitHub token revoke failed (%s); it expires on its own", type(exc).__name__
            )


def get_github_oauth_client() -> GitHubOAuthClient:
    return HttpGitHubOAuthClient()


# --- helpers --------------------------------------------------------------------------------


def _client_ip(request: Request) -> str:
    return client_ip(request)  # socket peer, or IDO_API_TRUSTED_IP_HEADER when set


def _throttle(request: Request) -> None:
    retry = limiter.hit(
        f"oauth:{_client_ip(request)}", get_settings().github_oauth_attempts_per_minute
    )
    if retry is not None:
        raise ApiError(
            429,
            "RATE_LIMITED",
            "Too many sign-in attempts. Try again shortly.",
            {"Retry-After": str(int(retry) + 1)},
        )


def _to_dashboard(cfg: OAuthConfig, fragment: str) -> RedirectResponse:
    resp = RedirectResponse(f"{cfg.dashboard_url}#{fragment}", status_code=302)
    resp.delete_cookie(
        COOKIE_NAME,
        path=COOKIE_PATH,
        secure=cfg.secure_cookie,
        httponly=True,
        samesite="lax",
    )
    return resp


def _fail_redirect(cfg: OAuthConfig, reason: str) -> RedirectResponse:
    return _to_dashboard(cfg, "/signin?" + urlencode({"oauth_error": reason}))


def _purge(session: Session, now: datetime) -> None:
    """Housekeeping on every start/exchange: old attempts and dead GitHub session keys."""
    session.execute(delete(OAuthLogin).where(OAuthLogin.created_at < now - _ROW_RETENTION))
    session.execute(
        delete(ApiKey).where(
            ApiKey.name == SESSION_KEY_NAME,
            or_(ApiKey.expires_at < now, ApiKey.revoked_at.is_not(None)),
        )
    )


def _refuse(
    session: Session, cfg: OAuthConfig, identity: GitHubIdentity, reason: str, why: str
) -> RedirectResponse:
    audit(
        session,
        actor=f"github:{identity.login}",
        action="oauth_sign_in_refused",
        entity_type="github_account",
        entity_id=identity.id,
        payload={"reason": why, "login": identity.login},
    )
    session.commit()
    return _fail_redirect(cfg, reason)


# --- routes ---------------------------------------------------------------------------------


class AuthMethodsOut(ApiModel):
    api_key: bool = True
    github: bool
    github_start_url: str | None


@router.get("/methods", response_model=AuthMethodsOut, summary="Which sign-in methods are on")
def auth_methods() -> AuthMethodsOut:
    on = oauth_config() is not None
    return AuthMethodsOut(github=on, github_start_url="/api/v1/auth/github/start" if on else None)


@router.get("/github/start", summary="Start 'Sign in with GitHub' (302 to GitHub)")
def github_start(request: Request, session: Session = Depends(get_session)) -> RedirectResponse:
    """`binding` = base64url(SHA-256(v)) of a random `v` the dashboard keeps in the tab's
    sessionStorage; /exchange later needs `v` itself (ties the result to this tab)."""
    cfg = _require_config()
    _throttle(request)
    binding = request.query_params.get("binding", "")
    if not _BINDING_RE.match(binding):
        return _fail_redirect(cfg, ERR_INVALID)
    now = _naive_utc()
    _purge(session, now)
    state = secrets.token_urlsafe(32)
    browser = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)  # 86 chars, inside RFC 7636's 43-128
    session.add(
        OAuthLogin(
            state_hash=_sha(state),
            browser_hash=_sha(browser),
            code_verifier=verifier,
            exchange_binding=binding,
            created_at=now,
            expires_at=now + STATE_TTL,
        )
    )
    session.commit()
    query = urlencode(
        {
            "client_id": cfg.client_id,
            "redirect_uri": cfg.callback_url,
            "state": state,
            "code_challenge": pkce_challenge(verifier),
            "code_challenge_method": "S256",
            "allow_signup": "false",
        }
    )
    resp = RedirectResponse(f"{GITHUB_AUTHORIZE_URL}?{query}", status_code=302)
    resp.set_cookie(
        COOKIE_NAME,
        browser,
        max_age=int(STATE_TTL.total_seconds()),
        path=COOKIE_PATH,
        secure=cfg.secure_cookie,
        httponly=True,
        samesite="lax",
    )
    return resp


@router.get("/github/callback", summary="GitHub returns here after the person approves")
def github_callback(
    request: Request,
    session: Session = Depends(get_session),
    client: GitHubOAuthClient = Depends(get_github_oauth_client),
) -> RedirectResponse:
    cfg = _require_config()
    _throttle(request)
    params = request.query_params
    state = params.get("state", "")
    code = params.get("code", "")
    if params.get("error"):
        reason = ERR_DENIED if params.get("error") == "access_denied" else ERR_GITHUB
        return _fail_redirect(cfg, reason)
    if not state or not code or len(state) > 200 or len(code) > 200:
        return _fail_redirect(cfg, ERR_INVALID)

    now = _naive_utc()
    row = session.scalar(select(OAuthLogin).where(OAuthLogin.state_hash == _sha(state)))
    browser = request.cookies.get(COOKIE_NAME, "")
    if (
        row is None
        or row.callback_at is not None
        or row.expires_at <= now
        or not browser
        or not hmac.compare_digest(_sha(browser), row.browser_hash)
    ):
        return _fail_redirect(cfg, ERR_INVALID)
    verifier = row.code_verifier
    # Single use, also against two callbacks racing: only one UPDATE matches.
    claimed = session.execute(
        update(OAuthLogin)
        .where(OAuthLogin.id == row.id, OAuthLogin.callback_at.is_(None))
        .values(callback_at=now, code_verifier="")
    )
    session.commit()
    if getattr(claimed, "rowcount", 0) != 1:
        return _fail_redirect(cfg, ERR_INVALID)

    try:
        token = client.exchange_code(cfg, code, verifier)
    except GitHubOAuthError as exc:
        logger.warning("GitHub sign-in: %s", exc)
        return _fail_redirect(cfg, ERR_GITHUB)
    try:
        identity = client.fetch_identity(token)
    except GitHubOAuthError as exc:
        logger.warning("GitHub sign-in: %s", exc)
        return _fail_redirect(cfg, ERR_GITHUB)
    finally:
        client.revoke_token(cfg, token)
        del token  # never stored

    # Sign in by GitHub's numeric account id, never by the login alone (a renamed login can
    # be registered by someone else). The id is linked by an admin: `ido users bind-github`.
    user = session.scalar(select(User).where(User.github_id == identity.id))
    if user is None:
        named = session.scalar(
            select(User).where(func.lower(User.github_username) == identity.login.lower())
        )
        if named is not None:
            if named.github_id is None:
                return _refuse(
                    session, cfg, identity, ERR_NOT_LINKED, "Ido user has no linked GitHub account"
                )
            return _refuse(
                session, cfg, identity, ERR_MISMATCH, "login linked to a different GitHub account"
            )
        # Self-serve: an open team invite bound to THIS numeric id creates the user.
        user = tenancy.user_from_invites(session, identity.login, identity.id)
        if user is None:
            return _refuse(session, cfg, identity, ERR_NOT_ALLOWED, "no Ido user")
    if not user.is_active:
        return _refuse(session, cfg, identity, ERR_NOT_ALLOWED, "Ido user is disabled")
    # Team invites bind here, by numeric id only (never by login).
    tenancy.accept_invites(session, user, identity.id)

    exchange = secrets.token_urlsafe(32)
    row.user_id = user.id
    row.exchange_hash = _sha(exchange)
    row.exchange_expires_at = now + EXCHANGE_TTL
    session.commit()
    return _to_dashboard(cfg, "/oauth?" + urlencode({"code": exchange}))


class ExchangeIn(ApiModel):
    code: str = Field(min_length=10, max_length=200)
    # the random value whose S256 the dashboard sent to /start (kept in sessionStorage)
    verifier: str = Field(min_length=43, max_length=128, pattern=r"^[A-Za-z0-9_-]{43,128}$")


class ExchangeOut(ApiModel):
    token: str
    expires_at: datetime
    login: str
    role: str


@router.post(
    "/github/exchange",
    response_model=ExchangeOut,
    summary="Trade the one-time code from the callback for a session key",
)
def github_exchange(
    body: ExchangeIn, request: Request, session: Session = Depends(get_session)
) -> ExchangeOut:
    _require_config()
    _throttle(request)
    now = _naive_utc()
    row = session.scalar(select(OAuthLogin).where(OAuthLogin.exchange_hash == _sha(body.code)))
    if (
        row is None
        or row.exchanged_at is not None
        or row.user_id is None
        or row.exchange_expires_at is None
        or row.exchange_expires_at <= now
    ):
        raise _fail(request, "This sign-in link has expired or was already used. Sign in again.")
    claimed = session.execute(
        update(OAuthLogin)
        .where(OAuthLogin.id == row.id, OAuthLogin.exchanged_at.is_(None))
        .values(exchanged_at=now)
    )
    if getattr(claimed, "rowcount", 0) != 1:
        session.rollback()
        raise _fail(request, "This sign-in link has expired or was already used. Sign in again.")
    # The code was claimed (burnt) above, so a wrong verifier cannot be retried against it.
    if not row.exchange_binding or not hmac.compare_digest(
        pkce_challenge(body.verifier), row.exchange_binding
    ):
        session.commit()
        raise _fail(request, "This sign-in was started in another tab or browser. Sign in again.")
    user = session.get(User, row.user_id)
    if user is None or not user.is_active:
        session.commit()
        raise _fail(request, "This account is disabled.")
    cfg = _require_config()
    _purge(session, now)
    key, token = create_api_key(session, user, name=SESSION_KEY_NAME)
    key.expires_at = now + timedelta(hours=cfg.session_hours)
    audit(
        session,
        actor=f"user:{user.github_username}",
        action="oauth_sign_in",
        entity_type="api_key",
        entity_id=key.prefix,
        payload={"role": user.role, "expires_at": key.expires_at.isoformat() + "Z"},
    )
    session.commit()
    return ExchangeOut(
        token=token,
        expires_at=key.expires_at.replace(tzinfo=UTC),
        login=user.github_username,
        role=user.role,
    )


class SignOutOut(ApiModel):
    revoked: bool


@router.post("/sign-out", response_model=SignOutOut, summary="End a GitHub sign-in session")
def sign_out(
    session: Session = Depends(get_session),
    principal: Principal = Depends(authenticate),
) -> SignOutOut:
    """Revokes the calling key when it is a GitHub session key. A pasted API key is left
    alone (the dashboard only forgets it): it may be in use elsewhere."""
    key = session.scalar(select(ApiKey).where(ApiKey.prefix == principal.key_prefix))
    if key is None or key.name != SESSION_KEY_NAME or key.revoked_at is not None:
        return SignOutOut(revoked=False)
    key.revoked_at = _naive_utc()
    audit(
        session,
        actor=principal.actor,
        action="oauth_sign_out",
        entity_type="api_key",
        entity_id=key.prefix,
    )
    session.commit()
    return SignOutOut(revoked=True)


__all__ = [
    "GitHubIdentity",
    "GitHubOAuthClient",
    "GitHubOAuthError",
    "HttpGitHubOAuthClient",
    "SESSION_KEY_NAME",
    "get_github_oauth_client",
    "oauth_config",
    "pkce_challenge",
    "router",
]

"""Linking an Ido user to one GitHub account (by GitHub's numeric account id).

"Sign in with GitHub" signs a person in by the numeric id, never by the login alone:
GitHub logins can be renamed and the old name registered by someone else. The id is
recorded by an administrator (`ido users create`, `ido users bind-github`), looked up
from GitHub's public users API at that moment, so the admin sees which account was
linked. A user without a linked id cannot use GitHub sign-in (API keys still work).
"""

from __future__ import annotations

import re

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ido.core.config import get_settings
from ido.db.models_human import User

GITHUB_API_URL = "https://api.github.com"
# GitHub logins: 1-39 characters, letters, digits and single inner hyphens.
_LOGIN_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?$")


class GitHubLinkError(Exception):
    """A plain-English reason the link could not be made."""


def valid_login(login: str) -> bool:
    return bool(_LOGIN_RE.match(login)) and "--" not in login


def lookup_github_account_id(login: str, timeout: float = 10.0) -> int:
    """GitHub's numeric id for `login` (public users API). Raises GitHubLinkError."""
    if not valid_login(login):
        raise GitHubLinkError(f"{login!r} is not a valid GitHub login")
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    token = get_settings().github_token  # optional, only for a higher rate limit
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        resp = httpx.get(f"{GITHUB_API_URL}/users/{login}", headers=headers, timeout=timeout)
    except httpx.HTTPError as exc:
        raise GitHubLinkError(f"GitHub could not be reached ({type(exc).__name__})") from None
    if resp.status_code == 404:
        raise GitHubLinkError(f"GitHub has no account named {login!r}")
    if resp.status_code != 200:
        raise GitHubLinkError(f"GitHub answered {resp.status_code}; try again later")
    try:
        body = resp.json()
    except ValueError:
        raise GitHubLinkError("GitHub sent an unreadable answer") from None
    uid = body.get("id") if isinstance(body, dict) else None
    found = body.get("login") if isinstance(body, dict) else None
    if not isinstance(uid, int) or not isinstance(found, str) or found.lower() != login.lower():
        raise GitHubLinkError("GitHub's answer did not match the login asked for")
    return uid


def _held_by_other(session: Session, user: User, github_id: int) -> str | None:
    other = session.scalar(select(User).where(User.github_id == github_id, User.id != user.id))
    return other.github_username if other is not None else None


def bind_github_id(session: Session, user: User, github_id: int) -> None:
    """Link `user` to `github_id`. Refuses an id already linked to another user."""
    if github_id <= 0:
        raise GitHubLinkError("a GitHub account id is a positive number")
    holder = _held_by_other(session, user, github_id)
    if holder is not None:
        raise GitHubLinkError(
            f"GitHub account {github_id} is already linked to Ido user {holder!r}"
        )
    user.github_id = github_id
    try:
        session.flush()
    except IntegrityError:
        # a concurrent link won the unique index between the check and the write. The
        # flush failed, so the transaction is rolled back: callers commit their other
        # work before linking (the CLI does).
        session.rollback()
        raise GitHubLinkError(
            f"GitHub account {github_id} was just linked to another Ido user"
        ) from None

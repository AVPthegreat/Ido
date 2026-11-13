"""GitHub App authentication: RS256 JWT → installation access token.

Flow (GitHub docs, "Authenticating as a GitHub App"):
  1. Sign a JWT with the App's private key: iss=app_id, exp<=10 min.
  2. POST /app/installations/{id}/access_tokens with the JWT → per-hour token.
Tokens are cached in-process and refreshed 5 minutes before expiry.

A personal access token (settings.github_token) bypasses all of this — for
local dev and `ido review-local`, where no App exists.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

import httpx
import jwt

from ido.core.config import Settings
from ido.core.errors import ConfigurationError

GITHUB_API = "https://api.github.com"
_JWT_LIFETIME = 9 * 60  # GitHub caps at 10 min; stay under
_REFRESH_MARGIN = 5 * 60


class GitHubAuthError(Exception):
    pass


class GitHubAppNotConfigured(GitHubAuthError, ConfigurationError):
    """The App id or private key is missing: retrying cannot help, so the
    job runner marks the job dead at once (it catches ConfigurationError)."""


def app_jwt(app_id: str, private_key: str) -> str:
    now = int(time.time())
    payload = {"iat": now - 60, "exp": now + _JWT_LIFETIME, "iss": app_id}
    try:
        return jwt.encode(payload, private_key, algorithm="RS256")
    except Exception as exc:  # noqa: BLE001 - key/format errors all mean "bad creds"
        raise GitHubAuthError(f"cannot sign App JWT: {exc}") from exc


@dataclass
class _CachedToken:
    token: str
    expires_at: float  # unix


class InstallationTokenSource:
    """Fetches and caches installation tokens; one instance per process."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings
        self._cache: dict[int, _CachedToken] = {}

    @property
    def settings(self) -> Settings:
        if self._settings is None:
            from ido.core.config import get_settings

            self._settings = get_settings()
        return self._settings

    def token_for(self, installation_id: int) -> str:
        cached = self._cache.get(installation_id)
        now = time.time()
        if cached and cached.expires_at - _REFRESH_MARGIN > now:
            return cached.token

        settings = self.settings
        if not (settings.github_app_id and settings.github_private_key_path):
            raise GitHubAppNotConfigured(
                "installation auth needs IDO_GITHUB_APP_ID + IDO_GITHUB_PRIVATE_KEY_PATH"
                " (or set IDO_GITHUB_TOKEN for a PAT)"
            )
        key_path = Path(settings.github_private_key_path)
        if not key_path.is_file():
            raise GitHubAppNotConfigured(f"private key file not found: {key_path}")
        private_key = key_path.read_text(encoding="utf-8")

        jwt_value = app_jwt(settings.github_app_id, private_key)
        resp = httpx.post(
            f"{GITHUB_API}/app/installations/{installation_id}/access_tokens",
            headers={
                "Authorization": f"Bearer {jwt_value}",
                "Accept": "application/vnd.github+json",
            },
            timeout=15,
        )
        if resp.status_code != 201:
            raise GitHubAuthError(
                f"installation token fetch failed ({resp.status_code}): {resp.text[:200]}"
            )
        data = resp.json()
        expires = data.get("expires_at")  # ISO 8601, e.g. 2026-10-09T12:34:56Z
        expires_at = _parse_iso(expires) if expires else now + 55 * 60
        token = data["token"]
        self._cache[installation_id] = _CachedToken(token, expires_at)
        return token


def _parse_iso(value: str) -> float:
    from datetime import datetime

    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.timestamp()
    except ValueError:
        return time.time() + 55 * 60


_token_source: InstallationTokenSource | None = None


def get_token_source() -> InstallationTokenSource:
    global _token_source
    if _token_source is None:
        _token_source = InstallationTokenSource()
    return _token_source

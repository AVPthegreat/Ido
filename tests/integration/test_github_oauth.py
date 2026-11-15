""" "Sign in with GitHub" (src/ido/api/v1/oauth.py) against a fake GitHub: never the network.

Covers: good login, unknown login, bad state, replayed state, another browser, missing
config (404 + button hidden), role enforcement after OAuth sign-in, the one-time exchange
code, account-id binding, sign-out, cookie flags, and that no redirect target comes from
the request.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from ido.db.models import AuditEvent, Finding

CALLBACK = "https://ido.test/api/v1/auth/github/callback"


@dataclass
class FakeGitHub:
    """Stands in for github.com: hands out a code per approval, checks PKCE like GitHub."""

    identity: tuple[str, int] = ("alice", 1001)
    fail_exchange: bool = False
    codes: dict[str, str] = field(default_factory=dict)  # code -> code_challenge
    tokens: set[str] = field(default_factory=set)
    revoked: list[str] = field(default_factory=list)
    exchanges: int = 0

    def approve(self, authorize_url: str) -> str:
        q = parse_qs(urlsplit(authorize_url).query)
        assert q["code_challenge_method"] == ["S256"]
        assert q["redirect_uri"] == [CALLBACK]
        code = f"code-{len(self.codes)}"
        self.codes[code] = q["code_challenge"][0]
        return code

    def exchange_code(self, cfg, code: str, code_verifier: str) -> str:
        from ido.api.v1.oauth import GitHubOAuthError, pkce_challenge

        self.exchanges += 1
        if self.fail_exchange:
            raise GitHubOAuthError("token exchange refused: bad_verification_code")
        challenge = self.codes.pop(code, None)  # GitHub codes are single-use too
        if challenge is None or pkce_challenge(code_verifier) != challenge:
            raise GitHubOAuthError("token exchange refused: bad_verification_code")
        assert cfg.callback_url == CALLBACK
        token = f"gho_fake_{self.exchanges}"
        self.tokens.add(token)
        return token

    def fetch_identity(self, access_token: str):
        from ido.api.v1.oauth import GitHubIdentity

        assert access_token in self.tokens
        return GitHubIdentity(login=self.identity[0], id=self.identity[1])

    def revoke_token(self, cfg, access_token: str) -> None:
        self.revoked.append(access_token)


@pytest.fixture
def oauth_env(monkeypatch: pytest.MonkeyPatch, db_session):
    monkeypatch.setenv("IDO_GITHUB_OAUTH_CLIENT_ID", "Iv1.testclient")
    monkeypatch.setenv("IDO_GITHUB_OAUTH_CLIENT_SECRET", "test-oauth-secret")
    monkeypatch.setenv("IDO_GITHUB_OAUTH_CALLBACK_URL", CALLBACK)
    from ido.core.config import get_settings

    get_settings.cache_clear()
    from ido.api.app import app
    from ido.api.v1.oauth import get_github_oauth_client
    from ido.api.v1.ratelimit import limiter
    from ido.demo.seed import seed_demo

    limiter.reset()
    seed_demo(db_session)
    db_session.commit()
    gh = FakeGitHub()
    app.dependency_overrides[get_github_oauth_client] = lambda: gh
    monkeypatch.setattr("ido.api.v1.routes.enqueue_review_job", lambda j: None)
    with TestClient(app, base_url="https://ido.test") as c:
        yield c, db_session, gh
    app.dependency_overrides.pop(get_github_oauth_client, None)
    limiter.reset()


def _user(session, login: str, role: str = "VIEWER", active: bool = True):
    from ido.api.v1.auth import create_user

    user = create_user(session, login, role)
    user.is_active = active
    session.commit()
    return user


def _start(c: TestClient):
    resp = c.get("/api/v1/auth/github/start", follow_redirects=False)
    assert resp.status_code == 302, resp.text
    loc = resp.headers["location"]
    assert loc.startswith("https://github.com/login/oauth/authorize?")
    return resp, loc, parse_qs(urlsplit(loc).query)["state"][0]


def _callback(c: TestClient, **params: str):
    return c.get("/api/v1/auth/github/callback", params=params, follow_redirects=False)


def _fragment(resp) -> tuple[str, dict[str, list[str]]]:
    assert resp.status_code == 302, resp.text
    loc = resp.headers["location"]
    base, _, frag = loc.partition("#")
    assert base == "/dashboard"  # always the configured target
    path, _, query = frag.partition("?")
    return path, parse_qs(query)


def _sign_in(c: TestClient, gh: FakeGitHub) -> dict:
    _, loc, state = _start(c)
    code = gh.approve(loc)
    path, q = _fragment(_callback(c, code=code, state=state))
    assert path == "/oauth", q
    resp = c.post("/api/v1/auth/github/exchange", json={"code": q["code"][0]})
    assert resp.status_code == 200, resp.text
    return resp.json()


def _h(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


class TestConfig:
    def test_off_without_config(self, monkeypatch: pytest.MonkeyPatch, db_session) -> None:
        from ido.api.app import app

        with TestClient(app, base_url="https://ido.test") as c:
            methods = c.get("/api/v1/auth/methods").json()
            assert methods == {"apiKey": True, "github": False, "githubStartUrl": None}
            for path in ("/api/v1/auth/github/start", "/api/v1/auth/github/callback"):
                resp = c.get(path, params={"code": "x", "state": "y"}, follow_redirects=False)
                assert resp.status_code == 404
                assert resp.json()["error"]["code"] == "NOT_FOUND"
            resp = c.post("/api/v1/auth/github/exchange", json={"code": "abcdefghijkl"})
            assert resp.status_code == 404

    def test_partial_config_is_off(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from ido.api.v1.oauth import oauth_config
        from ido.core.config import get_settings

        monkeypatch.setenv("IDO_GITHUB_OAUTH_CLIENT_ID", "id")
        monkeypatch.setenv("IDO_GITHUB_OAUTH_CALLBACK_URL", CALLBACK)
        get_settings.cache_clear()
        assert oauth_config() is None  # no secret
        monkeypatch.setenv("IDO_GITHUB_OAUTH_CLIENT_SECRET", "s")
        monkeypatch.setenv("IDO_GITHUB_OAUTH_DASHBOARD_URL", "//evil.example/x")
        get_settings.cache_clear()
        assert oauth_config() is None  # protocol-relative target refused
        monkeypatch.setenv("IDO_GITHUB_OAUTH_DASHBOARD_URL", "https://dash.example/dashboard")
        get_settings.cache_clear()
        cfg = oauth_config()
        assert cfg is not None and cfg.dashboard_url == "https://dash.example/dashboard"

    def test_methods_on(self, oauth_env) -> None:
        c, _, _ = oauth_env
        assert c.get("/api/v1/auth/methods").json() == {
            "apiKey": True,
            "github": True,
            "githubStartUrl": "/api/v1/auth/github/start",
        }


class TestFlow:
    def test_good_login(self, oauth_env) -> None:
        c, s, gh = oauth_env
        _user(s, "Alice", "REVIEWER")  # GitHub logins are case-insensitive
        start, loc, _ = _start(c)
        q = parse_qs(urlsplit(loc).query)
        assert q["client_id"] == ["Iv1.testclient"] and q["allow_signup"] == ["false"]
        assert "client_secret" not in loc and "test-oauth-secret" not in loc
        cookie = start.headers["set-cookie"].lower()
        for flag in ("httponly", "secure", "samesite=lax", "path=/api/v1/auth/github"):
            assert flag in cookie

        body = _sign_in(c, gh)
        assert body["login"] == "Alice" and body["role"] == "REVIEWER"
        assert body["token"].startswith("ido_")
        me = c.get("/api/v1/me", headers=_h(body["token"])).json()
        assert me["login"] == "Alice" and me["scopes"] == ["read", "resolve"]

        from ido.db.models_human import ApiKey, OAuthLogin, User

        key = s.scalar(select(ApiKey).where(ApiKey.name == "session:github-oauth"))
        assert key is not None and key.expires_at is not None
        left = key.expires_at - datetime.now(UTC).replace(tzinfo=None)
        assert timedelta(hours=7) < left <= timedelta(hours=8)
        # GitHub's token was revoked and appears nowhere in Ido's database
        assert gh.revoked == ["gho_fake_1"]
        s.expire_all()
        row = s.scalar(select(OAuthLogin).where(OAuthLogin.exchanged_at.is_not(None)))
        assert row is not None and row.code_verifier == ""
        for value in (row.state_hash, row.browser_hash, row.exchange_hash or ""):
            assert "gho_" not in value
        assert s.scalar(select(User.github_id).where(User.github_username == "Alice")) == 1001
        actions = set(s.scalars(select(AuditEvent.action)))
        assert "oauth_sign_in" in actions

    def test_unknown_login_is_refused(self, oauth_env) -> None:
        c, s, gh = oauth_env
        gh.identity = ("mallory", 666)
        _, loc, state = _start(c)
        path, q = _fragment(_callback(c, code=gh.approve(loc), state=state))
        assert path == "/signin" and q == {"oauth_error": ["not_allowed"]}
        from ido.db.models_human import User

        assert s.scalar(select(User).where(User.github_username == "mallory")) is None
        assert len(gh.revoked) == 1  # token dropped even on refusal
        assert "oauth_sign_in_refused" in set(s.scalars(select(AuditEvent.action)))

    def test_disabled_user_is_refused(self, oauth_env) -> None:
        c, s, gh = oauth_env
        _user(s, "alice", active=False)
        _, loc, state = _start(c)
        _, q = _fragment(_callback(c, code=gh.approve(loc), state=state))
        assert q == {"oauth_error": ["not_allowed"]}

    def test_bad_state(self, oauth_env) -> None:
        c, s, gh = oauth_env
        _user(s, "alice")
        _, loc, _ = _start(c)
        code = gh.approve(loc)
        for state in ("forged-state", "", "x" * 500):
            _, q = _fragment(_callback(c, code=code, state=state))
            assert q == {"oauth_error": ["invalid"]}
        assert gh.exchanges == 0  # GitHub is never asked with a bad state

    def test_replayed_state(self, oauth_env) -> None:
        c, s, gh = oauth_env
        _user(s, "alice")
        _, loc, state = _start(c)
        code = gh.approve(loc)
        # the browser cookie is cleared by the first callback; put it back to prove the
        # server-side single-use check holds on its own
        cookie = c.cookies.get("ido_oauth_browser")
        path, _ = _fragment(_callback(c, code=code, state=state))
        assert path == "/oauth"
        c.cookies.set("ido_oauth_browser", cookie, domain="ido.test", path="/api/v1/auth/github")
        _, q = _fragment(_callback(c, code=code, state=state))
        assert q == {"oauth_error": ["invalid"]}
        assert gh.exchanges == 1

    def test_expired_state(self, oauth_env) -> None:
        c, s, gh = oauth_env
        _user(s, "alice")
        _, loc, state = _start(c)
        from ido.db.models_human import OAuthLogin

        row = s.scalar(select(OAuthLogin))
        row.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
        s.commit()
        _, q = _fragment(_callback(c, code=gh.approve(loc), state=state))
        assert q == {"oauth_error": ["invalid"]}

    def test_other_browser_is_refused(self, oauth_env) -> None:
        """Login CSRF: a callback URL started in the attacker's browser does not work in
        the victim's browser (no matching HttpOnly nonce cookie)."""
        c, s, gh = oauth_env
        _user(s, "alice")
        _, loc, state = _start(c)
        code = gh.approve(loc)
        c.cookies.clear()
        _, q = _fragment(_callback(c, code=code, state=state))
        assert q == {"oauth_error": ["invalid"]}
        assert gh.exchanges == 0

    def test_github_denied_and_failures(self, oauth_env) -> None:
        c, s, gh = oauth_env
        _user(s, "alice")
        _, q = _fragment(_callback(c, error="access_denied", state="whatever"))
        assert q == {"oauth_error": ["denied"]}
        gh.fail_exchange = True
        _, loc, state = _start(c)
        resp = _callback(c, code=gh.approve(loc), state=state)
        _, q = _fragment(resp)
        assert q == {"oauth_error": ["github_failed"]}
        assert "bad_verification_code" not in resp.headers["location"]

    def test_redirect_never_follows_the_request(self, oauth_env) -> None:
        c, s, gh = oauth_env
        _user(s, "alice")
        _, loc, state = _start(c)
        resp = _callback(
            c,
            code=gh.approve(loc),
            state=state,
            redirect_uri="https://evil.example",
            next="https://evil.example",
        )
        assert resp.headers["location"].startswith("/dashboard#/oauth?code=")

    def test_exchange_code_is_single_use(self, oauth_env) -> None:
        c, s, gh = oauth_env
        _user(s, "alice")
        _, loc, state = _start(c)
        _, q = _fragment(_callback(c, code=gh.approve(loc), state=state))
        code = q["code"][0]
        assert c.post("/api/v1/auth/github/exchange", json={"code": code}).status_code == 200
        again = c.post("/api/v1/auth/github/exchange", json={"code": code})
        assert again.status_code == 401
        assert again.json()["error"]["code"] == "UNAUTHENTICATED"
        bad = c.post("/api/v1/auth/github/exchange", json={"code": "not-a-real-code-123"})
        assert bad.status_code == 401

    def test_exchange_code_expires(self, oauth_env) -> None:
        c, s, gh = oauth_env
        _user(s, "alice")
        _, loc, state = _start(c)
        _, q = _fragment(_callback(c, code=gh.approve(loc), state=state))
        from ido.db.models_human import OAuthLogin

        s.expire_all()
        row = s.scalar(select(OAuthLogin))
        row.exchange_expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
        s.commit()
        resp = c.post("/api/v1/auth/github/exchange", json={"code": q["code"][0]})
        assert resp.status_code == 401

    def test_account_id_binding(self, oauth_env) -> None:
        """After the first sign-in binds alice to GitHub id 1001, a different GitHub account
        that later holds the login "alice" is refused."""
        c, s, gh = oauth_env
        _user(s, "alice")
        _sign_in(c, gh)
        gh.identity = ("alice", 2002)
        _, loc, state = _start(c)
        _, q = _fragment(_callback(c, code=gh.approve(loc), state=state))
        assert q == {"oauth_error": ["account_mismatch"]}


class TestRolesAndSession:
    def test_viewer_cannot_resolve_after_oauth(self, oauth_env) -> None:
        c, s, gh = oauth_env
        _user(s, "alice", "VIEWER")
        token = _sign_in(c, gh)["token"]
        fid = s.scalar(select(Finding.id).limit(1))
        resp = c.post(
            f"/api/v1/findings/{fid}/resolve",
            headers=_h(token),
            json={"action": "DISMISSED", "reason": "not a bug here"},
        )
        assert resp.status_code == 403
        assert resp.json()["error"]["code"] == "INSUFFICIENT_SCOPE"

    def test_role_comes_from_ido_and_demotion_applies_at_once(self, oauth_env) -> None:
        c, s, gh = oauth_env
        user = _user(s, "alice", "REPO_ADMIN")
        token = _sign_in(c, gh)["token"]
        assert "admin" in c.get("/api/v1/me", headers=_h(token)).json()["scopes"]
        user.role = "VIEWER"
        s.commit()
        assert c.get("/api/v1/me", headers=_h(token)).json()["scopes"] == ["read"]

    def test_sign_out_revokes_session_key_only(self, oauth_env) -> None:
        c, s, gh = oauth_env
        from ido.api.v1.auth import create_api_key

        user = _user(s, "alice", "REVIEWER")
        _, pasted = create_api_key(s, user)
        s.commit()
        token = _sign_in(c, gh)["token"]
        out = c.post("/api/v1/auth/sign-out", headers=_h(token))
        assert out.status_code == 200 and out.json() == {"revoked": True}
        assert c.get("/api/v1/me", headers=_h(token)).status_code == 401
        # a pasted API key is not revoked by the dashboard's sign-out
        assert c.post("/api/v1/auth/sign-out", headers=_h(pasted)).json() == {"revoked": False}
        assert c.get("/api/v1/me", headers=_h(pasted)).status_code == 200

    def test_session_expires(self, oauth_env) -> None:
        c, s, gh = oauth_env
        from ido.db.models_human import ApiKey

        _user(s, "alice")
        token = _sign_in(c, gh)["token"]
        s.expire_all()
        key = s.scalar(select(ApiKey).where(ApiKey.name == "session:github-oauth"))
        key.expires_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(seconds=1)
        s.commit()
        assert c.get("/api/v1/me", headers=_h(token)).status_code == 401

    def test_start_is_rate_limited(self, oauth_env, monkeypatch: pytest.MonkeyPatch) -> None:
        c, _, _ = oauth_env
        from ido.core.config import get_settings

        monkeypatch.setenv("IDO_GITHUB_OAUTH_ATTEMPTS_PER_MINUTE", "2")
        get_settings.cache_clear()
        codes = [
            c.get("/api/v1/auth/github/start", follow_redirects=False).status_code for _ in range(3)
        ]
        assert codes == [302, 302, 429]

"""Self-serve onboarding, plans and billing (TEST MODE), all against fakes: no network.

Covers: installation webhook -> tenant -> admin (by numeric id); invites bound by id at
GitHub sign-in (a recycled login gets nothing); isolation between tenants; the Free plan
limit pausing reviews with one PR note; Razorpay and Stripe webhook signatures (valid,
invalid, replayed, stale), idempotency, out-of-order events; past_due grace; cancel;
checkout; live keys refused; "billing not configured"; uninstall auto-cancel.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from datetime import UTC, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from ido.db.models import (
    AuditEvent,
    Installation,
    JobStatus,
    PullRequest,
    Repository,
    ReviewJob,
    utcnow_naive,
)
from ido.db.models_billing import (
    BillingEvent,
    Plan,
    PlanUsage,
    Subscription,
    Tenant,
    TenantMember,
)
from ido.db.models_human import User
from ido.github.fake import FakeGitHubClient
from tests.integration.test_github_oauth import CALLBACK, FakeGitHub, _fragment, _start

RZP_WEBHOOK_SECRET = "rzp-test-webhook-secret"
STRIPE_WEBHOOK_SECRET = "whsec_test_fake"
ACCOUNTS = {"bob": 2002, "carol": 3003, "mallory": 6666}


class FakeProviderApi:
    """Stands in for api.razorpay.com and api.stripe.com (an httpx MockTransport)."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []
        self.fail = False
        self.n = 0

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = request.content.decode()
        self.calls.append((request.method, str(request.url), body))
        if self.fail:
            return httpx.Response(500, json={"error": "down"})
        self.n += 1
        url = str(request.url)
        if url.endswith("/v1/subscriptions") and "razorpay" in url:
            return httpx.Response(
                200, json={"id": f"sub_rzp{self.n}", "short_url": f"https://rzp.io/i/x{self.n}"}
            )
        if url.endswith("/v1/checkout/sessions"):
            return httpx.Response(
                200,
                json={"id": f"cs_test_{self.n}", "url": f"https://checkout.stripe.com/c/{self.n}"},
            )
        return httpx.Response(200, json={"id": "ok"})


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch, db_session):
    settings = {
        "IDO_SELF_SERVE_ENABLED": "true",
        "IDO_GITHUB_OAUTH_CLIENT_ID": "Iv1.testclient",
        "IDO_GITHUB_OAUTH_CLIENT_SECRET": "test-oauth-secret",
        "IDO_GITHUB_OAUTH_CALLBACK_URL": CALLBACK,
        "IDO_RAZORPAY_KEY_ID": "rzp_test_fakekey",
        "IDO_RAZORPAY_KEY_SECRET": "fake-secret",
        "IDO_RAZORPAY_WEBHOOK_SECRET": RZP_WEBHOOK_SECRET,
        "IDO_RAZORPAY_PLAN_ID_TEAM": "plan_fake",
        "IDO_STRIPE_SECRET_KEY": "sk_test_fake",
        "IDO_STRIPE_WEBHOOK_SECRET": STRIPE_WEBHOOK_SECRET,
        "IDO_STRIPE_PRICE_ID_TEAM": "price_fake",
        "IDO_BILLING_RETURN_URL": "https://ido.test/#/team",
    }
    for k, v in settings.items():
        monkeypatch.setenv(k, v)
    from ido.core.config import get_settings

    get_settings.cache_clear()
    from ido.api.app import app
    from ido.api.v1.github_link import GitHubLinkError
    from ido.api.v1.oauth import get_github_oauth_client
    from ido.api.v1.ratelimit import limiter
    from ido.api.v1.teams import get_account_lookup
    from ido.billing.providers import build_providers, get_billing_providers

    api = FakeProviderApi()
    http = httpx.Client(transport=httpx.MockTransport(api.handler))

    def lookup(login: str) -> int:
        if login.lower() not in ACCOUNTS:
            raise GitHubLinkError(f"GitHub has no account named {login!r}")
        return ACCOUNTS[login.lower()]

    gh = FakeGitHub()
    limiter.reset()
    app.dependency_overrides[get_github_oauth_client] = lambda: gh
    app.dependency_overrides[get_account_lookup] = lambda: lookup
    app.dependency_overrides[get_billing_providers] = lambda: build_providers(http=http)
    monkeypatch.setattr("ido.billing.service.build_providers", lambda: build_providers(http=http))
    monkeypatch.setattr("ido.api.routers.webhooks.ingest_webhook", lambda *a, **k: None)
    with TestClient(app, base_url="https://ido.test") as c:
        yield c, db_session, gh, api
    for dep in (get_github_oauth_client, get_account_lookup, get_billing_providers):
        app.dependency_overrides.pop(dep, None)
    limiter.reset()


# --- helpers --------------------------------------------------------------------------------


def _gh_webhook(c: TestClient, event: str, payload: dict):
    from ido.github.webhook import compute_signature

    body = json.dumps(payload).encode()
    return c.post(
        "/api/webhooks/github",
        content=body,
        headers={
            "Content-Type": "application/json",
            "X-GitHub-Event": event,
            "X-GitHub-Delivery": f"d-{uuid.uuid4().hex}",
            "X-Hub-Signature-256": compute_signature("test-secret", body),
        },
    )


def _install(
    c: TestClient,
    inst_id: int,
    account: str,
    sender: tuple[str, int],
    repos: list[tuple[int, str]],
    account_id: int | None = None,
):
    acct = {"login": account, "type": "Organization", "id": account_id or 50_000 + len(account)}
    resp = _gh_webhook(
        c,
        "installation",
        {
            "action": "created",
            "installation": {"id": inst_id, "account": acct},
            "repositories": [{"id": rid, "full_name": name} for rid, name in repos],
            "sender": {"login": sender[0], "id": sender[1], "type": "User"},
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _tenant(session, inst_id: int) -> Tenant:
    session.expire_all()
    inst = session.scalar(select(Installation).where(Installation.installation_id == inst_id))
    tenant = session.scalar(select(Tenant).where(Tenant.installation_id == inst.id))
    assert tenant is not None
    return tenant


def _key(session, login: str) -> dict[str, str]:
    from ido.api.v1.auth import create_api_key

    user = session.scalar(select(User).where(User.github_username == login))
    _, token = create_api_key(session, user, name="test")
    session.commit()
    return {"Authorization": f"Bearer {token}"}


def _two_teams(c, session):
    _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api"), (12, "acme/web")])
    _install(c, 202, "globex", ("gina", 7007), [(21, "globex/core")])
    return _tenant(session, 101), _tenant(session, 202)


def _pr(session, repo_full_name: str, number: int = 1) -> PullRequest:
    repo = session.scalar(select(Repository).where(Repository.full_name == repo_full_name))
    pr = PullRequest(repository_id=repo.id, number=number, head_sha="a" * 40, title="t")
    session.add(pr)
    session.commit()
    return pr


def _sign_in_as(c: TestClient, gh: FakeGitHub, login: str, gid: int):
    gh.identity = (login, gid)
    _, loc, state = _start(c)
    code = gh.approve(loc)
    resp = c.get(
        "/api/v1/auth/github/callback",
        params={"code": code, "state": state},
        follow_redirects=False,
    )
    return _fragment(resp)


def _rzp(c: TestClient, body: dict, *, event_id: str | None = None, secret=RZP_WEBHOOK_SECRET):
    raw = json.dumps(body).encode()
    sig = hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return c.post(
        "/api/v1/webhooks/billing/razorpay",
        content=raw,
        headers={
            "Content-Type": "application/json",
            "X-Razorpay-Signature": sig,
            "X-Razorpay-Event-Id": event_id or f"evt_{uuid.uuid4().hex[:14]}",
        },
    )


def _rzp_event(
    event: str, sub_id: str, status: str, *, created: int | None = None, qty=1, hint=None
):
    now = int(time.time())
    return {
        "entity": "event",
        "event": event,
        "created_at": created or now,
        "payload": {
            "subscription": {
                "entity": {
                    "id": sub_id,
                    "status": status,
                    "quantity": qty,
                    "current_end": now + 30 * 86400,
                    "notes": {"ido_tenant_id": str(hint)} if hint else {},
                }
            }
        },
    }


def _stripe(c: TestClient, body: dict, *, stamp: int | None = None, secret=STRIPE_WEBHOOK_SECRET):
    raw = json.dumps(body).encode()
    t = stamp if stamp is not None else int(time.time())
    sig = hmac.new(secret.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
    return c.post(
        "/api/v1/webhooks/billing/stripe",
        content=raw,
        headers={"Content-Type": "application/json", "Stripe-Signature": f"t={t},v1={sig}"},
    )


def _stripe_sub_event(etype: str, sub_id: str, status: str, tenant_id: int, qty: int = 3):
    now = int(time.time())
    return {
        "id": f"evt_{uuid.uuid4().hex[:14]}",
        "type": etype,
        "created": now,
        "data": {
            "object": {
                "id": sub_id,
                "status": status,
                "customer": "cus_1",
                "cancel_at_period_end": False,
                "metadata": {"ido_tenant_id": str(tenant_id)},
                "items": {
                    "data": [{"id": "si_1", "quantity": qty, "current_period_end": now + 86400}]
                },
            }
        },
    }


def _activate_razorpay(c, session, tenant: Tenant, headers, seats: int = 2) -> Subscription:
    resp = c.post(
        f"/api/v1/teams/{tenant.id}/billing/checkout",
        json={"currency": "INR", "seats": seats},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    session.expire_all()
    sub = session.scalar(select(Subscription).where(Subscription.tenant_id == tenant.id))
    r = _rzp(
        c, _rzp_event("subscription.activated", sub.provider_subscription_id, "active", qty=seats)
    )
    assert r.json() == {"status": "applied"}
    session.expire_all()
    return session.get(Subscription, sub.id)


# --- onboarding -----------------------------------------------------------------------------


class TestOnboarding:
    def test_installation_creates_tenant_and_admin_by_numeric_id(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        member = session.scalar(select(TenantMember).where(TenantMember.tenant_id == tenant.id))
        user = session.get(User, member.user_id)
        assert member.role == "admin"
        assert user.github_id == 1001 and user.github_username == "alice"
        assert user.role == "REVIEWER"  # never the operator's REPO_ADMIN
        assert user.allowed_repositories == []
        h = _key(session, "alice")
        teams = c.get("/api/v1/teams", headers=h).json()
        assert teams["selfServe"] is True and teams["data"][0]["role"] == "admin"
        team = c.get(f"/api/v1/teams/{tenant.id}", headers=h).json()
        assert team["checklist"] == {
            "appInstalled": True,
            "repositoriesSelected": True,
            "firstReview": False,
            "teammatesInvited": False,
            "done": False,
        }
        assert team["usage"]["plan"]["code"] == "free"
        assert [r["fullName"] for r in c.get("/api/v1/repositories", headers=h).json()["data"]] == [
            "acme/api"
        ]

    def test_self_serve_off_creates_nothing(self, env, monkeypatch) -> None:
        c, session, _, _ = env
        from ido.core.config import get_settings

        monkeypatch.setenv("IDO_SELF_SERVE_ENABLED", "false")
        get_settings.cache_clear()
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        assert session.scalar(select(func.count(Tenant.id))) == 0
        assert session.scalar(select(func.count(User.id))) == 0

    def test_installer_login_held_by_other_user_gets_nothing(self, env) -> None:
        c, session, _, _ = env
        from ido.api.v1.auth import create_user

        create_user(session, "alice", "VIEWER", [])  # operator user, no GitHub id
        session.commit()
        _install(c, 101, "acme", ("Alice", 9999), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        assert session.scalar(select(func.count(TenantMember.id))) == 0
        assert session.scalar(select(User).where(User.github_username == "alice")).github_id is None
        actions = set(session.scalars(select(AuditEvent.action)))
        assert "tenant_created_without_admin" in actions and tenant.status == "active"

    def test_browser_install_callback_never_creates_a_tenant(self, env) -> None:
        """The callback's installation id is untrusted: only the signed webhook counts."""
        c, session, _, _ = env
        from ido.installations.service import register_from_callback

        register_from_callback(
            session,
            installation_id=555,
            setup_action="install",
            actor="user:x",
            fetcher=lambda i: ({"login": "evil", "type": "User"}, [{"id": 5, "full_name": "e/x"}]),
        )
        session.commit()
        assert session.scalar(select(func.count(Tenant.id))) == 0


class TestInvites:
    def test_invite_binds_at_first_sign_in_by_numeric_id(self, env) -> None:
        c, session, gh, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        h = _key(session, "alice")
        resp = c.post(f"/api/v1/teams/{tenant.id}/invites", json={"login": "bob"}, headers=h)
        assert resp.status_code == 201, resp.text
        assert resp.json()["status"] == "open"

        path, q = _sign_in_as(c, gh, "bob", 2002)
        assert path == "/oauth", q
        bob = session.scalar(select(User).where(User.github_id == 2002))
        assert bob is not None and bob.role == "REVIEWER" and bob.allowed_repositories == []
        assert (
            session.scalar(select(TenantMember).where(TenantMember.user_id == bob.id)).role
            == "member"
        )
        team = c.get(f"/api/v1/teams/{tenant.id}", headers=h).json()
        assert team["checklist"]["teammatesInvited"] is True
        assert team["invites"][0]["status"] == "accepted"

    def test_recycled_login_cannot_take_an_invite(self, env) -> None:
        c, session, gh, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        c.post(
            f"/api/v1/teams/{tenant.id}/invites",
            json={"login": "bob"},
            headers=_key(session, "alice"),
        )
        # bob renamed; someone else registered "bob" (a different numeric id)
        path, q = _sign_in_as(c, gh, "bob", 4242)
        assert path == "/signin" and q["oauth_error"] == ["not_allowed"]
        assert session.scalar(select(User).where(User.github_username == "bob")) is None

    def test_self_sign_in_without_invite_gets_nothing(self, env) -> None:
        c, session, gh, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        path, q = _sign_in_as(c, gh, "mallory", 6666)
        assert path == "/signin" and q["oauth_error"] == ["not_allowed"]
        assert session.scalar(select(func.count(User.id))) == 1

    def test_invite_is_refused_for_unknown_account_and_by_members(self, env) -> None:
        c, session, gh, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        h = _key(session, "alice")
        resp = c.post(f"/api/v1/teams/{tenant.id}/invites", json={"login": "nobody"}, headers=h)
        assert resp.status_code == 422
        c.post(f"/api/v1/teams/{tenant.id}/invites", json={"login": "bob"}, headers=h)
        _sign_in_as(c, gh, "bob", 2002)
        hb = _key(session, "bob")
        resp = c.post(
            f"/api/v1/teams/{tenant.id}/invites",
            json={"login": "carol", "role": "admin"},
            headers=hb,
        )
        assert resp.status_code == 403  # a member cannot invite (no self-escalation)
        assert c.get(f"/api/v1/teams/{tenant.id}", headers=hb).json()["invites"] == []

    def test_revoked_or_expired_invite_does_not_bind(self, env) -> None:
        c, session, gh, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        h = _key(session, "alice")
        inv = c.post(f"/api/v1/teams/{tenant.id}/invites", json={"login": "bob"}, headers=h).json()
        assert c.post(f"/api/v1/teams/{tenant.id}/invites/{inv['id']}/revoke", headers=h).json()[
            "ok"
        ]
        path, _ = _sign_in_as(c, gh, "bob", 2002)
        assert path == "/signin"

    def test_last_admin_cannot_be_removed_and_removal_is_immediate(self, env) -> None:
        c, session, gh, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        h = _key(session, "alice")
        alice = session.scalar(select(User).where(User.github_username == "alice"))
        resp = c.post(f"/api/v1/teams/{tenant.id}/members/{alice.id}/remove", headers=h)
        assert resp.status_code == 409
        c.post(f"/api/v1/teams/{tenant.id}/invites", json={"login": "bob"}, headers=h)
        _sign_in_as(c, gh, "bob", 2002)
        hb = _key(session, "bob")
        assert c.get("/api/v1/repositories", headers=hb).json()["pagination"]["total"] == 1
        bob = session.scalar(select(User).where(User.github_username == "bob"))
        assert c.post(f"/api/v1/teams/{tenant.id}/members/{bob.id}/remove", headers=h).json()["ok"]
        assert c.get("/api/v1/repositories", headers=hb).json()["pagination"]["total"] == 0
        assert c.get(f"/api/v1/teams/{tenant.id}", headers=hb).status_code == 404


class TestIsolation:
    def test_tenants_never_see_each_other(self, env) -> None:
        c, session, _, _ = env
        acme, globex = _two_teams(c, session)
        h = _key(session, "alice")
        names = [r["fullName"] for r in c.get("/api/v1/repositories", headers=h).json()["data"]]
        assert names == ["acme/api", "acme/web"]
        other_pr = _pr(session, "globex/core")
        assert c.get(f"/api/v1/pull-requests/{other_pr.id}", headers=h).status_code == 404
        assert c.get(f"/api/v1/teams/{globex.id}", headers=h).status_code == 404
        resp = c.post(f"/api/v1/teams/{globex.id}/invites", json={"login": "bob"}, headers=h)
        assert resp.status_code == 404
        resp = c.post(
            f"/api/v1/teams/{globex.id}/billing/checkout",
            json={"currency": "INR", "seats": 1},
            headers=h,
        )
        assert resp.status_code == 404
        globex_repo = session.scalar(
            select(Repository).where(Repository.full_name == "globex/core")
        )
        resp = c.post(
            f"/api/v1/teams/{acme.id}/covered-repositories",
            json={"repositoryIds": [globex_repo.id]},
            headers=h,
        )
        assert resp.status_code == 404
        assert c.get("/api/v1/audit-events", headers=h).status_code == 403  # scoped key

    def test_forged_tenant_hint_cannot_attach_a_subscription(self, env) -> None:
        """Stripe metadata only links a pending checkout of THAT tenant."""
        c, session, _, _ = env
        acme, globex = _two_teams(c, session)
        body = _stripe_sub_event("customer.subscription.created", "sub_x", "active", globex.id)
        resp = _stripe(c, body)
        assert resp.status_code == 409 and resp.json() == {"status": "unknown_subscription"}
        assert session.scalar(select(func.count(Subscription.id))) == 0
        assert session.scalar(select(func.count(BillingEvent.id))) == 0  # retried later


# --- plans and limits ---------------------------------------------------------------------------


def _fake_pipeline(monkeypatch, *, model_calls: int) -> None:
    """The worker up to the pipeline, with a pipeline that makes `model_calls` calls."""
    from types import SimpleNamespace

    from ido.llm.client import NoLLM
    from ido.llm.router import ModelRouter
    from ido.repo_config import RepoConfig

    def pipeline(session, *, budget, **kw):
        budget.calls += model_calls
        return SimpleNamespace(review_id=None, posted=False, posted_inline=0, stored_findings=0)

    monkeypatch.setattr("ido.review.jobs.load_repo_config_github", lambda *a: RepoConfig())
    monkeypatch.setattr("ido.review.jobs.build_router", lambda: ModelRouter.single(NoLLM()))
    monkeypatch.setattr("ido.review.jobs.run_pipeline", pipeline)
    monkeypatch.setattr("ido.review.jobs._observe_outcomes", lambda *a: None)


def _job(session, pr: PullRequest) -> ReviewJob:
    job = ReviewJob(pull_request_id=pr.id, commit_sha=pr.head_sha)
    session.add(job)
    session.commit()
    return job


class TestPlanLimits:
    def _small_free_plan(self, session, reviews: int = 2) -> None:
        from ido.billing.plans import ensure_plans

        ensure_plans(session)
        session.get(Plan, "free").reviews_per_month = reviews
        session.commit()

    def test_free_limit_pauses_with_one_pr_note(self, env, monkeypatch) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        self._small_free_plan(session)
        pr = _pr(session, "acme/api")
        gh = FakeGitHubClient(pull={}, files=[])
        monkeypatch.setattr("ido.review.jobs.build_github_client", lambda s, r: gh)

        from ido.review.jobs import run_review_job

        _fake_pipeline(monkeypatch, model_calls=1)
        for _ in range(2):
            run_review_job(str(_job(session, pr).id))
        assert session.scalar(select(func.count(PlanUsage.id))) == 2
        assert not [x for x in gh.calls if x["op"] == "post_issue_comment"]

        over = [_job(session, pr), _job(session, pr)]
        for job in over:
            run_review_job(str(job.id))
        session.expire_all()
        assert session.scalar(select(func.count(PlanUsage.id))) == 2  # never counted
        for job in over:
            assert session.get(ReviewJob, job.id).status == JobStatus.succeeded.value
        notes = [x for x in gh.calls if x["op"] == "post_issue_comment"]
        assert len(notes) == 1  # once per PR per month, not per push
        assert "paused reviews" in notes[0]["body"] and "Nothing was charged" in notes[0]["body"]
        skipped = session.scalar(
            select(func.count(AuditEvent.id)).where(AuditEvent.action == "job_skipped_plan_limit")
        )
        assert skipped == 2
        tenant = _tenant(session, 101)
        usage = c.get(f"/api/v1/teams/{tenant.id}", headers=_key(session, "alice")).json()["usage"]
        assert usage["paused"] is True and "paused" in usage["banner"]

    def test_retried_job_is_counted_once(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        from ido.billing.plans import reserve_review

        pr = _pr(session, "acme/api")
        repo = session.get(Repository, pr.repository_id)
        job_id = uuid.uuid4()
        assert reserve_review(session, job_id=job_id, repository=repo).allowed
        assert reserve_review(session, job_id=job_id, repository=repo).allowed
        assert session.scalar(select(func.count(PlanUsage.id))) == 1

    def test_free_plan_covers_one_repository_admin_can_pick(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api"), (12, "acme/web")])
        from ido.billing.plans import reserve_review

        api = session.scalar(select(Repository).where(Repository.full_name == "acme/api"))
        web = session.scalar(select(Repository).where(Repository.full_name == "acme/web"))
        refused = reserve_review(session, job_id=uuid.uuid4(), repository=web)
        assert not refused.allowed and refused.reason == "repository_not_covered"
        assert "acme" not in refused.message  # public PRs never see team or repo names
        tenant = _tenant(session, 101)
        h = _key(session, "alice")
        resp = c.post(
            f"/api/v1/teams/{tenant.id}/covered-repositories",
            json={"repositoryIds": [web.id, api.id]},
            headers=h,
        )
        assert resp.status_code == 422  # two repositories on a one-repository plan
        resp = c.post(
            f"/api/v1/teams/{tenant.id}/covered-repositories",
            json={"repositoryIds": [web.id]},
            headers=h,
        )
        assert resp.status_code == 200
        session.expire_all()
        assert reserve_review(session, job_id=uuid.uuid4(), repository=web).allowed
        assert not reserve_review(session, job_id=uuid.uuid4(), repository=api).allowed

    def test_operator_installation_without_tenant_has_no_plan(self, env, monkeypatch) -> None:
        c, session, _, _ = env
        from ido.billing.plans import reserve_review
        from ido.core.config import get_settings

        monkeypatch.setenv("IDO_SELF_SERVE_ENABLED", "false")
        get_settings.cache_clear()
        _install(c, 909, "ops", ("op", 1), [(91, "ops/x")])
        repo = session.scalar(select(Repository).where(Repository.full_name == "ops/x"))
        for _ in range(60):
            assert reserve_review(session, job_id=uuid.uuid4(), repository=repo).allowed
        assert session.scalar(select(func.count(PlanUsage.id))) == 0

    def test_team_plan_is_per_seat_and_covers_all_repos(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api"), (12, "acme/web")])
        tenant = _tenant(session, 101)
        _activate_razorpay(c, session, tenant, _key(session, "alice"), seats=3)
        from ido.billing.plans import effective_plan, reserve_review

        eff = effective_plan(session, tenant)
        assert eff.plan.code == "team" and eff.seats == 3 and eff.review_limit == 600
        web = session.scalar(select(Repository).where(Repository.full_name == "acme/web"))
        assert reserve_review(session, job_id=uuid.uuid4(), repository=web).allowed


# --- billing ------------------------------------------------------------------------------------


class TestCheckout:
    def test_razorpay_checkout_changes_nothing_until_the_webhook(self, env) -> None:
        c, session, _, api = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        h = _key(session, "alice")
        resp = c.post(
            f"/api/v1/teams/{tenant.id}/billing/checkout",
            json={"currency": "INR", "seats": 2},
            headers=h,
        )
        assert resp.status_code == 200, resp.text
        out = resp.json()
        assert out["provider"] == "razorpay" and out["testMode"] is True
        assert out["url"].startswith("https://rzp.io/")
        sent = json.loads(api.calls[-1][2])
        assert sent["quantity"] == 2 and sent["notes"] == {"ido_tenant_id": str(tenant.id)}
        team = c.get(f"/api/v1/teams/{tenant.id}", headers=h).json()
        assert team["usage"]["plan"]["code"] == "free"  # pending: nothing paid yet
        _rzp(c, _rzp_event("subscription.activated", "sub_rzp1", "active", qty=2))
        team = c.get(f"/api/v1/teams/{tenant.id}", headers=h).json()
        assert team["usage"]["plan"]["code"] == "team" and team["usage"]["seats"] == 2
        resp = c.post(
            f"/api/v1/teams/{tenant.id}/billing/checkout",
            json={"currency": "USD", "seats": 1},
            headers=h,
        )
        assert resp.status_code == 409  # one subscription per team

    def test_stripe_subscription_event_before_checkout_completed(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        h = _key(session, "alice")
        resp = c.post(
            f"/api/v1/teams/{tenant.id}/billing/checkout",
            json={"currency": "USD", "seats": 3},
            headers=h,
        )
        assert resp.json()["url"].startswith("https://checkout.stripe.com/")
        body = _stripe_sub_event("customer.subscription.created", "sub_S1", "active", tenant.id)
        assert _stripe(c, body).json() == {"status": "applied"}
        done = {
            "id": "evt_done",
            "type": "checkout.session.completed",
            "created": int(time.time()),
            "data": {"object": {"id": "cs_test_1", "subscription": "sub_S1", "customer": "cus_1"}},
        }
        assert _stripe(c, done).json() == {"status": "applied"}
        session.expire_all()
        sub = session.scalar(select(Subscription))
        assert (sub.status, sub.seats, sub.provider_subscription_id, sub.provider_item_id) == (
            "active",
            3,
            "sub_S1",
            "si_1",
        )

    def test_seat_change_and_cancel_go_to_the_provider(self, env) -> None:
        c, session, _, api = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        h = _key(session, "alice")
        sub = _activate_razorpay(c, session, tenant, h)
        assert c.post(
            f"/api/v1/teams/{tenant.id}/billing/seats", json={"seats": 5}, headers=h
        ).json()["ok"]
        method, url, body = api.calls[-1]
        assert method == "PATCH" and url.endswith(f"/subscriptions/{sub.provider_subscription_id}")
        assert json.loads(body) == {"quantity": 5, "schedule_change_at": "cycle_end"}
        session.expire_all()
        assert session.get(Subscription, sub.id).seats == 2  # until the provider confirms
        assert c.post(f"/api/v1/teams/{tenant.id}/billing/cancel", headers=h).json()["ok"]
        assert api.calls[-1][1].endswith("/cancel")

    def test_provider_down_is_a_clear_503_and_writes_nothing(self, env) -> None:
        c, session, _, api = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        api.fail = True
        resp = c.post(
            f"/api/v1/teams/{tenant.id}/billing/checkout",
            json={"currency": "INR", "seats": 1},
            headers=_key(session, "alice"),
        )
        assert resp.status_code == 503 and "Nothing was charged" in resp.json()["error"]["message"]
        assert session.scalar(select(func.count(Subscription.id))) == 0

    def test_member_cannot_pay_or_cancel(self, env) -> None:
        c, session, gh, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        c.post(
            f"/api/v1/teams/{tenant.id}/invites",
            json={"login": "bob"},
            headers=_key(session, "alice"),
        )
        _sign_in_as(c, gh, "bob", 2002)
        hb = _key(session, "bob")
        for path, body in (
            ("billing/checkout", {"currency": "INR", "seats": 1}),
            ("billing/cancel", None),
            ("billing/seats", {"seats": 2}),
        ):
            assert (
                c.post(f"/api/v1/teams/{tenant.id}/{path}", json=body, headers=hb).status_code
                == 403
            )

    def test_uninstall_cancels_the_subscription(self, env) -> None:
        c, session, _, api = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        _activate_razorpay(c, session, tenant, _key(session, "alice"))
        resp = _gh_webhook(
            c,
            "installation",
            {"action": "deleted", "installation": {"id": 101, "account": {"login": "acme"}}},
        )
        assert resp.status_code == 200
        assert api.calls[-1][1].endswith("/cancel")
        assert _tenant(session, 101).status == "removed"
        actions = set(session.scalars(select(AuditEvent.action)))
        assert "billing_auto_cancel" in actions


class TestWebhooks:
    def _sub(self, c, session) -> tuple[Tenant, Subscription]:
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        return tenant, _activate_razorpay(c, session, tenant, _key(session, "alice"))

    def test_razorpay_bad_signature_is_401_and_writes_nothing(self, env) -> None:
        c, session, _, _ = env
        tenant, sub = self._sub(c, session)
        before = session.scalar(select(func.count(BillingEvent.id)))
        body = _rzp_event("subscription.cancelled", sub.provider_subscription_id, "cancelled")
        assert _rzp(c, body, secret="wrong").status_code == 401
        raw = json.dumps(body).encode()
        resp = c.post(
            "/api/v1/webhooks/billing/razorpay",
            content=raw,
            headers={"X-Razorpay-Event-Id": "evt_nosig"},
        )
        assert resp.status_code == 401
        session.expire_all()
        assert session.scalar(select(func.count(BillingEvent.id))) == before
        assert session.get(Subscription, sub.id).status == "active"

    def test_razorpay_replay_same_id_or_same_body_is_a_no_op(self, env) -> None:
        c, session, _, _ = env
        tenant, sub = self._sub(c, session)
        body = _rzp_event("subscription.pending", sub.provider_subscription_id, "pending")
        assert _rzp(c, body, event_id="evt_A").json() == {"status": "applied"}
        assert _rzp(c, body, event_id="evt_A").json() == {"status": "duplicate"}
        assert _rzp(c, body, event_id="evt_B").json() == {"status": "duplicate"}  # same body
        session.expire_all()
        assert (
            session.scalar(
                select(func.count(BillingEvent.id)).where(
                    BillingEvent.event_id.in_(["evt_A", "evt_B"])
                )
            )
            == 1
        )

    def test_razorpay_stale_body_is_refused(self, env) -> None:
        c, session, _, _ = env
        tenant, sub = self._sub(c, session)
        old = int(time.time()) - 10 * 86400
        body = _rzp_event(
            "subscription.cancelled", sub.provider_subscription_id, "cancelled", created=old
        )
        assert _rzp(c, body).status_code == 400
        session.expire_all()
        assert session.get(Subscription, sub.id).status == "active"

    def test_out_of_order_event_never_undoes_a_newer_one(self, env) -> None:
        c, session, _, _ = env
        tenant, sub = self._sub(c, session)
        now = int(time.time())
        newer = _rzp_event(
            "subscription.cancelled", sub.provider_subscription_id, "cancelled", created=now + 5
        )
        older = _rzp_event(
            "subscription.charged", sub.provider_subscription_id, "active", created=now - 60
        )
        assert _rzp(c, newer).json() == {"status": "applied"}
        assert _rzp(c, older).json() == {"status": "stale"}
        session.expire_all()
        assert session.get(Subscription, sub.id).status == "cancelled"

    def test_stripe_signature_valid_invalid_and_old_timestamp(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        c.post(
            f"/api/v1/teams/{tenant.id}/billing/checkout",
            json={"currency": "USD", "seats": 1},
            headers=_key(session, "alice"),
        )
        body = _stripe_sub_event("customer.subscription.updated", "sub_S9", "active", tenant.id)
        assert _stripe(c, body, secret="whsec_wrong").status_code == 401
        assert _stripe(c, body, stamp=int(time.time()) - 3600).status_code == 401  # replay window
        assert _stripe(c, body).json() == {"status": "applied"}
        assert _stripe(c, body).json() == {"status": "duplicate"}
        resp = c.post(
            "/api/v1/webhooks/billing/stripe",
            content=json.dumps(body).encode(),
            headers={"Stripe-Signature": "garbage"},
        )
        assert resp.status_code == 401

    def test_past_due_keeps_the_plan_for_the_grace_period_then_free(self, env) -> None:
        c, session, _, _ = env
        tenant, sub = self._sub(c, session)
        from ido.billing.plans import effective_plan

        _rzp(c, _rzp_event("subscription.pending", sub.provider_subscription_id, "pending", qty=2))
        session.expire_all()
        sub = session.get(Subscription, sub.id)
        assert sub.status == "past_due" and sub.past_due_since is not None
        now = utcnow_naive()
        assert effective_plan(session, tenant, now).state == "grace"
        assert effective_plan(session, tenant, now).plan.code == "team"
        later = now + timedelta(days=8)
        assert effective_plan(session, tenant, later).state == "lapsed"
        assert effective_plan(session, tenant, later).plan.code == "free"
        banner = c.get(f"/api/v1/teams/{tenant.id}", headers=_key(session, "alice")).json()[
            "usage"
        ]["banner"]
        assert "payment failed" in banner.lower()
        # payment recovered
        _rzp(c, _rzp_event("subscription.charged", sub.provider_subscription_id, "active", qty=2))
        session.expire_all()
        assert session.get(Subscription, sub.id).past_due_since is None

    def test_cancelled_keeps_the_paid_period_and_is_final(self, env) -> None:
        c, session, _, _ = env
        tenant, sub = self._sub(c, session)
        from ido.billing.plans import effective_plan

        _rzp(c, _rzp_event("subscription.cancelled", sub.provider_subscription_id, "cancelled"))
        session.expire_all()
        eff = effective_plan(session, tenant)
        assert eff.state == "ending" and eff.plan.code == "team"
        assert (
            effective_plan(session, tenant, utcnow_naive() + timedelta(days=40)).plan.code == "free"
        )
        # a late "active" for a cancelled subscription never revives it
        _rzp(c, _rzp_event("subscription.charged", sub.provider_subscription_id, "active"))
        session.expire_all()
        assert session.get(Subscription, sub.id).status == "cancelled"


class TestConfiguration:
    def test_live_keys_are_refused_without_the_switch(self, monkeypatch) -> None:
        from ido.billing.providers import build_providers, provider_statuses
        from ido.core.config import get_settings

        for k, v in {
            "IDO_RAZORPAY_KEY_ID": "rzp_live_x",
            "IDO_RAZORPAY_KEY_SECRET": "s",
            "IDO_RAZORPAY_WEBHOOK_SECRET": "w",
            "IDO_RAZORPAY_PLAN_ID_TEAM": "plan_x",
            "IDO_STRIPE_SECRET_KEY": "sk_live_x",
            "IDO_STRIPE_WEBHOOK_SECRET": "whsec_x",
            "IDO_STRIPE_PRICE_ID_TEAM": "price_x",
            "IDO_BILLING_RETURN_URL": "https://ido.test/",
        }.items():
            monkeypatch.setenv(k, v)
        get_settings.cache_clear()
        assert [s.state for s in provider_statuses()] == ["refused_live", "refused_live"]
        assert build_providers() == {}
        monkeypatch.setenv("IDO_BILLING_LIVE", "1")
        get_settings.cache_clear()
        assert [(s.state, s.live) for s in provider_statuses()] == [("ok", True), ("ok", True)]
        monkeypatch.setenv("IDO_STRIPE_SECRET_KEY", "pk_test_wrongkind")
        get_settings.cache_clear()
        assert provider_statuses()[1].state == "invalid_key"

    def test_no_keys_billing_not_configured_everything_else_works(
        self, db_session, monkeypatch
    ) -> None:
        monkeypatch.setenv("IDO_SELF_SERVE_ENABLED", "true")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        from ido.api.app import app
        from ido.api.v1.ratelimit import limiter

        limiter.reset()
        with TestClient(app, base_url="https://ido.test") as c:
            _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
            tenant = _tenant(db_session, 101)
            h = _key(db_session, "alice")
            team = c.get(f"/api/v1/teams/{tenant.id}", headers=h).json()
            assert team["billing"]["configured"] is False
            assert {p["state"] for p in team["billing"]["providers"]} == {"not_configured"}
            assert team["usage"]["plan"]["code"] == "free"
            resp = c.post(
                f"/api/v1/teams/{tenant.id}/billing/checkout",
                json={"currency": "INR", "seats": 1},
                headers=h,
            )
            assert resp.status_code == 503 and resp.json()["error"]["code"] == "BILLING_OFF"
            resp = c.post("/api/v1/webhooks/billing/razorpay", content=b"{}")
            assert resp.status_code == 404
        limiter.reset()


class TestEdges:
    def test_checkout_paid_after_uninstall_is_cancelled_at_once(self, env) -> None:
        c, session, _, api = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        c.post(
            f"/api/v1/teams/{tenant.id}/billing/checkout",
            json={"currency": "INR", "seats": 1},
            headers=_key(session, "alice"),
        )
        _gh_webhook(
            c,
            "installation",
            {"action": "deleted", "installation": {"id": 101, "account": {"login": "acme"}}},
        )
        calls = len(api.calls)
        assert _rzp(c, _rzp_event("subscription.activated", "sub_rzp1", "active")).json() == {
            "status": "applied"
        }
        assert len(api.calls) == calls + 1 and api.calls[-1][1].endswith("/sub_rzp1/cancel")

    def test_fix_previews_respect_the_plan(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api"), (12, "acme/web")])
        from ido.billing.plans import check_extra_llm_work, ensure_plans

        api = session.scalar(select(Repository).where(Repository.full_name == "acme/api"))
        web = session.scalar(select(Repository).where(Repository.full_name == "acme/web"))
        assert check_extra_llm_work(session, api).allowed
        assert not check_extra_llm_work(session, web).allowed
        ensure_plans(session)
        session.get(Plan, "free").reviews_per_month = 0
        session.commit()
        refused = check_extra_llm_work(session, api)
        assert not refused.allowed and refused.reason == "review_limit"


class TestReviewFixes:
    """The eight findings of the independent review of PR #24."""

    def test_1_reinstall_reattaches_the_team_keeping_usage_and_plan(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")], account_id=777)
        tenant = _tenant(session, 101)
        sub = _activate_razorpay(c, session, tenant, _key(session, "alice"))
        from ido.billing.plans import reserve_review, reviews_used

        repo = session.scalar(select(Repository).where(Repository.full_name == "acme/api"))
        assert reserve_review(session, job_id=uuid.uuid4(), repository=repo).allowed
        session.commit()
        _gh_webhook(
            c,
            "installation",
            {"action": "deleted", "installation": {"id": 101, "account": {"login": "acme"}}},
        )
        _install(c, 303, "acme", ("alice", 1001), [(11, "acme/api")], account_id=777)
        again = _tenant(session, 303)
        assert again.id == tenant.id and again.status == "active"
        assert session.scalar(select(func.count(Tenant.id))) == 1
        assert reviews_used(session, tenant.id) == 1  # no fresh Free quota by reinstalling
        assert session.get(Subscription, sub.id).tenant_id == tenant.id
        assert "tenant_reattached" in set(session.scalars(select(AuditEvent.action)))

    def test_2_pr_notes_name_no_team_plan_or_repository(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "secretco", ("alice", 1001), [(11, "secretco/a"), (12, "secretco/b")])
        from ido.billing.plans import ensure_plans, reserve_review

        b = session.scalar(select(Repository).where(Repository.full_name == "secretco/b"))
        a = session.scalar(select(Repository).where(Repository.full_name == "secretco/a"))
        m1 = reserve_review(session, job_id=uuid.uuid4(), repository=b).message
        ensure_plans(session)
        session.get(Plan, "free").reviews_per_month = 0
        session.commit()
        m2 = reserve_review(session, job_id=uuid.uuid4(), repository=a).message
        for msg in (m1, m2):
            assert msg and "secretco" not in msg and "Free" not in msg

    def test_3_ambiguous_tenant_hint_is_not_linked(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        for n in (1, 2):
            session.add(
                Subscription(
                    tenant_id=tenant.id,
                    provider="stripe",
                    plan_code="team",
                    currency="USD",
                    provider_checkout_id=f"cs_old_{n}",
                )
            )
        session.commit()
        body = _stripe_sub_event("customer.subscription.created", "sub_S5", "active", tenant.id)
        assert _stripe(c, body).status_code == 409
        session.expire_all()
        assert all(
            r.provider_subscription_id is None for r in session.scalars(select(Subscription))
        )
        done = {
            "id": "evt_done5",
            "type": "checkout.session.completed",
            "created": int(time.time()),
            "data": {"object": {"id": "cs_old_2", "subscription": "sub_S5"}},
        }
        assert _stripe(c, done).json() == {"status": "applied"}
        assert _stripe(c, body).json() == {"status": "applied"}  # the provider's retry
        session.expire_all()
        linked = session.scalar(
            select(Subscription).where(Subscription.provider_subscription_id == "sub_S5")
        )
        assert linked.provider_checkout_id == "cs_old_2" and linked.status == "active"

    def test_4_unmatched_event_is_not_stored_and_retry_applies(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        body = _rzp_event("subscription.activated", "sub_later", "active", hint=tenant.id)
        resp = _rzp(c, body, event_id="evt_retry")
        assert resp.status_code == 409  # ours and recent: retried
        assert session.scalar(select(func.count(BillingEvent.id))) == 0
        session.add(
            Subscription(
                tenant_id=tenant.id,
                provider="razorpay",
                plan_code="team",
                currency="INR",
                provider_subscription_id="sub_later",
            )
        )
        session.commit()
        assert _rzp(c, body, event_id="evt_retry").json() == {"status": "applied"}
        # an event about no subscription at all is acknowledged and stored
        other = {"entity": "event", "event": "payment.captured", "created_at": int(time.time())}
        assert _rzp(c, other).json() == {"status": "ignored"}

    def test_9_foreign_or_old_unmatched_events_are_acked_never_retried_forever(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        # a subscription made in the provider dashboard (no Ido metadata)
        foreign = _rzp(c, _rzp_event("subscription.activated", "sub_manual", "active"))
        assert foreign.status_code == 200 and foreign.json() == {"status": "ignored"}
        # ours, but still unmatched two hours later: acknowledged + operator alert
        old = int(time.time()) - 2 * 3600
        late = _rzp_event("subscription.charged", "sub_lost", "active", created=old, hint=tenant.id)
        resp = _rzp(c, late)
        assert resp.status_code == 200 and resp.json() == {"status": "ignored"}
        session.expire_all()
        results = set(session.scalars(select(BillingEvent.result)))
        assert {"ignored", "unmatched_alert"} <= results
        assert "billing_unmatched_event" in set(session.scalars(select(AuditEvent.action)))

    def test_5_checkout_reused_and_a_second_paid_subscription_is_cancelled(self, env) -> None:
        c, session, _, api = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        h = _key(session, "alice")
        path = f"/api/v1/teams/{tenant.id}/billing/checkout"
        first = c.post(path, json={"currency": "INR", "seats": 2}, headers=h).json()
        calls = len(api.calls)
        again = c.post(path, json={"currency": "INR", "seats": 2}, headers=h).json()
        assert again["url"] == first["url"] and len(api.calls) == calls  # no second link
        assert c.post(path, json={"currency": "INR", "seats": 3}, headers=h).status_code == 409
        # an older open checkout (past the reuse hour) gets paid as well
        session.add(
            Subscription(
                tenant_id=tenant.id,
                provider="razorpay",
                plan_code="team",
                currency="INR",
                provider_subscription_id="sub_older",
                created_at=utcnow_naive() - timedelta(hours=3),
            )
        )
        session.commit()
        _rzp(c, _rzp_event("subscription.activated", "sub_older", "active"))
        _rzp(c, _rzp_event("subscription.activated", "sub_rzp1", "active", qty=2))
        method, url, body = api.calls[-1]
        newest = max(session.scalars(select(Subscription)), key=lambda r: r.created_at)
        assert newest.provider_subscription_id == "sub_rzp1"  # the later checkout goes
        assert url.endswith("/subscriptions/sub_rzp1/cancel")
        assert json.loads(body) == {"cancel_at_cycle_end": 0}  # at once, no renewal
        flag = session.scalar(
            select(AuditEvent).where(AuditEvent.action == "billing_duplicate_subscription")
        )
        assert flag.payload["cancelled_at_provider"] is True
        assert flag.payload["refund_needed"] is True

    def test_6_subscription_rows_are_read_with_a_row_lock(self, env, monkeypatch) -> None:
        c, session, _, _ = env
        tenant, sub = TestWebhooks()._sub(c, session)
        from ido.billing import service
        from ido.billing.providers import ProviderEvent

        seen: list = []
        real = session.scalar

        def spy(stmt, *a, **k):
            seen.append(stmt)
            return real(stmt, *a, **k)

        monkeypatch.setattr(session, "scalar", spy)
        event = ProviderEvent(
            event_id="e", event_type="x", created_at=None, subscription_id="sub_rzp1"
        )
        assert service._find_subscription(session, "razorpay", event).id == sub.id
        assert seen and all(getattr(s, "_for_update_arg", None) is not None for s in seen)

    def test_7_failed_first_payment_gives_no_grace(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        c.post(
            f"/api/v1/teams/{tenant.id}/billing/checkout",
            json={"currency": "INR", "seats": 5},
            headers=_key(session, "alice"),
        )
        _rzp(c, _rzp_event("subscription.pending", "sub_rzp1", "pending", qty=5))
        session.expire_all()
        from ido.billing.plans import effective_plan

        assert session.scalar(select(Subscription)).status == "pending"
        assert effective_plan(session, tenant).plan.code == "free"

    @pytest.mark.parametrize(("calls", "counted"), [(0, 0), (1, 1)])
    def test_8_review_counted_only_when_a_model_was_called(
        self, env, monkeypatch, calls: int, counted: int
    ) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        pr = _pr(session, "acme/api")
        monkeypatch.setattr(
            "ido.review.jobs.build_github_client", lambda s, r: FakeGitHubClient(pull={}, files=[])
        )
        _fake_pipeline(monkeypatch, model_calls=calls)
        from ido.review.jobs import run_review_job

        job = _job(session, pr)
        run_review_job(str(job.id))
        session.expire_all()
        assert session.get(ReviewJob, job.id).status == JobStatus.succeeded.value
        assert session.scalar(select(func.count(PlanUsage.id))) == counted


class TestRecheckFixes:
    """The four problems found in the re-check of PR #24."""

    def test_10_reinstall_brings_back_only_the_installer(self, env) -> None:
        c, session, gh, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")], account_id=777)
        tenant = _tenant(session, 101)
        h = _key(session, "alice")
        c.post(f"/api/v1/teams/{tenant.id}/invites", json={"login": "bob"}, headers=h)
        _sign_in_as(c, gh, "bob", 2002)
        c.post(f"/api/v1/teams/{tenant.id}/invites", json={"login": "carol"}, headers=h)
        _gh_webhook(
            c,
            "installation",
            {"action": "deleted", "installation": {"id": 101, "account": {"login": "acme"}}},
        )
        _install(c, 303, "acme", ("alice", 1001), [(11, "acme/api")], account_id=777)
        session.expire_all()
        hb = _key(session, "bob")
        assert c.get("/api/v1/repositories", headers=hb).json()["pagination"]["total"] == 0
        assert c.get(f"/api/v1/teams/{tenant.id}", headers=hb).status_code == 404
        team = c.get(f"/api/v1/teams/{tenant.id}", headers=h).json()
        assert [m["login"] for m in team["members"]] == ["alice"]
        states = {(i["login"], i["status"]) for i in team["invites"]}
        assert ("bob", "to_confirm") in states and ("carol", "revoked") in states
        path, _ = _sign_in_as(c, gh, "carol", 3003)  # the old invite no longer binds
        assert path == "/signin"
        _sign_in_as(c, gh, "bob", 2002)  # signing in alone does not bring bob back
        assert c.get(f"/api/v1/teams/{tenant.id}", headers=hb).status_code == 404
        inv = next(i for i in team["invites"] if i["status"] == "to_confirm")
        assert c.post(f"/api/v1/teams/{tenant.id}/invites/{inv['id']}/confirm", headers=h).json()[
            "ok"
        ]
        assert c.get("/api/v1/repositories", headers=hb).json()["pagination"]["total"] == 1

    def test_11_duplicate_keeps_the_healthy_one_and_the_refund_stays_open(
        self, env, monkeypatch
    ) -> None:
        c, session, _, api = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        older = Subscription(
            tenant_id=tenant.id,
            provider="razorpay",
            plan_code="team",
            currency="INR",
            status="past_due",
            provider_subscription_id="sub_unpaid",
            created_at=utcnow_naive() - timedelta(days=40),
        )
        newer = Subscription(
            tenant_id=tenant.id,
            provider="razorpay",
            plan_code="team",
            currency="INR",
            provider_subscription_id="sub_paid",
        )
        session.add_all([older, newer])
        session.commit()
        from ido.billing import service

        locked: list[int] = []
        real_lock = service._lock_tenant
        monkeypatch.setattr(
            service, "_lock_tenant", lambda s, tid: locked.append(tid) or real_lock(s, tid)
        )
        _rzp(c, _rzp_event("subscription.activated", "sub_paid", "active"))
        assert locked == [tenant.id]  # activations of a team are serialised
        assert api.calls[-1][1].endswith("/subscriptions/sub_unpaid/cancel")  # past_due goes
        h = _key(session, "alice")
        usage = c.get(f"/api/v1/teams/{tenant.id}", headers=h).json()["usage"]
        assert usage["refundOwed"] is True and "refunded" in usage["banner"]
        from ido.api.v1.auth import create_user

        create_user(session, "ops", "REPO_ADMIN", None)
        session.commit()
        ho = _key(session, "ops")
        assert c.get("/api/v1/billing/refunds", headers=h).status_code == 403  # team admin
        refunds = c.get("/api/v1/billing/refunds", headers=ho).json()
        assert refunds[0]["subscriptionId"] == "sub_unpaid"
        resp = c.post(
            f"/api/v1/billing/refunds/{refunds[0]['id']}/handled",
            json={"note": "refunded rfnd_1"},
            headers=ho,
        )
        assert resp.json()["ok"] is True
        usage = c.get(f"/api/v1/teams/{tenant.id}", headers=h).json()["usage"]
        assert usage["refundOwed"] is False

    def test_12_stripe_resume_instead_of_a_second_checkout(self, env) -> None:
        c, session, _, api = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        h = _key(session, "alice")
        c.post(
            f"/api/v1/teams/{tenant.id}/billing/checkout",
            json={"currency": "USD", "seats": 2},
            headers=h,
        )
        _stripe(c, _stripe_sub_event("customer.subscription.created", "sub_R", "active", tenant.id))
        assert c.post(f"/api/v1/teams/{tenant.id}/billing/cancel", headers=h).json()["ok"]
        usage = c.get(f"/api/v1/teams/{tenant.id}", headers=h).json()["usage"]
        assert usage["canResume"] is True
        resp = c.post(
            f"/api/v1/teams/{tenant.id}/billing/checkout",
            json={"currency": "USD", "seats": 2},
            headers=h,
        )
        assert resp.status_code == 409 and resp.json()["error"]["code"] == "RESUME_AVAILABLE"
        out = c.post(f"/api/v1/teams/{tenant.id}/billing/resume", headers=h).json()
        assert out["ok"] and out["url"] is None
        method, url, body = api.calls[-1]
        assert url.endswith("/subscriptions/sub_R") and body == "cancel_at_period_end=false"
        usage = c.get(f"/api/v1/teams/{tenant.id}", headers=h).json()["usage"]
        assert usage["canResume"] is False

    def test_13_razorpay_resume_starts_at_period_end_and_is_no_duplicate(self, env) -> None:
        c, session, _, api = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        h = _key(session, "alice")
        sub = _activate_razorpay(c, session, tenant, h, seats=2)
        c.post(f"/api/v1/teams/{tenant.id}/billing/cancel", headers=h)
        out = c.post(f"/api/v1/teams/{tenant.id}/billing/resume", headers=h).json()
        assert out["url"].startswith("https://rzp.io/")
        sent = json.loads(api.calls[-1][2])
        session.expire_all()
        end = session.get(Subscription, sub.id).current_period_end
        assert sent["quantity"] == 2
        assert sent["start_at"] == int(end.replace(tzinfo=UTC).timestamp())
        new_id = max(
            r.provider_subscription_id or "" for r in session.scalars(select(Subscription))
        )
        calls = len(api.calls)
        _rzp(c, _rzp_event("subscription.activated", new_id, "active", qty=2))
        assert len(api.calls) == calls  # the ending one simply runs out: nothing cancelled
        assert (
            session.scalar(
                select(func.count(AuditEvent.id)).where(
                    AuditEvent.action == "billing_duplicate_subscription"
                )
            )
            == 0
        )


class TestFinalRecheck:
    """The last four items of the final re-check of PR #24."""

    def test_14_webhook_locks_the_team_row_before_the_subscription(self, env, monkeypatch) -> None:
        c, session, _, _ = env
        tenant, sub = TestWebhooks()._sub(c, session)
        from ido.billing import service

        order: list[str] = []
        real = session.scalar

        def spy(stmt, *a, **k):
            if getattr(stmt, "_for_update_arg", None) is not None:
                order.append(stmt.column_descriptions[0]["name"])
            return real(stmt, *a, **k)

        monkeypatch.setattr(session, "scalar", spy)
        event = service.ProviderEvent(
            event_id="e-lock",
            event_type="subscription.charged",
            created_at=utcnow_naive(),
            subscription_id=sub.provider_subscription_id,
            status="active",
        )
        assert service.apply_event(session, "razorpay", event, "sha-lock") == "applied"
        assert order[:2] == ["Tenant", "Subscription"]

    def test_15_resume_refused_without_a_known_period_end(self, env) -> None:
        c, session, _, api = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        session.add(
            Subscription(
                tenant_id=tenant.id,
                provider="razorpay",
                plan_code="team",
                currency="INR",
                status="active",
                provider_subscription_id="sub_noend",
                cancel_at_period_end=True,
            )
        )
        session.commit()
        calls = len(api.calls)
        resp = c.post(f"/api/v1/teams/{tenant.id}/billing/resume", headers=_key(session, "alice"))
        assert resp.status_code == 409 and resp.json()["error"]["code"] == "PERIOD_END_UNKNOWN"
        assert len(api.calls) == calls  # nothing started, nothing charged

    def test_16_switch_from_razorpay_to_stripe_waits_for_the_paid_period(self, env) -> None:
        c, session, _, api = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        tenant = _tenant(session, 101)
        end = (utcnow_naive() + timedelta(days=10)).replace(microsecond=0)
        sub = Subscription(
            tenant_id=tenant.id,
            provider="razorpay",
            plan_code="team",
            currency="INR",
            status="active",
            provider_subscription_id="sub_ending",
            cancel_at_period_end=True,
            current_period_end=end,
        )
        session.add(sub)
        session.commit()
        h = _key(session, "alice")
        path = f"/api/v1/teams/{tenant.id}/billing/checkout"
        resp = c.post(path, json={"currency": "USD", "seats": 1}, headers=h)
        assert resp.status_code == 200, resp.text
        from urllib.parse import parse_qs

        form = parse_qs(api.calls[-1][2])
        assert form["subscription_data[trial_end]"] == [
            str(int(end.replace(tzinfo=UTC).timestamp()))
        ]
        # under two days left: refused instead of an overlapping charge
        session.query(Subscription).filter(Subscription.provider == "stripe").delete()
        sub = session.get(Subscription, sub.id)
        sub.current_period_end = utcnow_naive() + timedelta(hours=20)
        session.commit()
        assert c.post(path, json={"currency": "USD", "seats": 1}, headers=h).status_code == 409

    def test_17_students_see_only_their_own_prs_and_teaching_needs_admin(self, env) -> None:
        c, session, gh, _ = env
        _install(c, 101, "college", ("alice", 1001), [(11, "college/lab")])
        tenant = _tenant(session, 101)
        h = _key(session, "alice")
        c.post(
            f"/api/v1/teams/{tenant.id}/invites",
            json={"login": "bob", "role": "student"},
            headers=h,
        )
        c.post(f"/api/v1/teams/{tenant.id}/invites", json={"login": "carol"}, headers=h)
        _sign_in_as(c, gh, "bob", 2002)
        _sign_in_as(c, gh, "carol", 3003)
        mine = _pr(session, "college/lab", 1)
        theirs = _pr(session, "college/lab", 2)
        mine.author_github_id, theirs.author_github_id = 2002, 3003
        session.commit()
        hb, hc = _key(session, "bob"), _key(session, "carol")
        listed = c.get("/api/v1/pull-requests", headers=hb).json()["data"]
        assert [p["id"] for p in listed] == [mine.id]
        assert c.get(f"/api/v1/pull-requests/{theirs.id}", headers=hb).status_code == 404
        assert c.get(f"/api/v1/pull-requests/{mine.id}", headers=hb).status_code == 200
        assert c.get("/api/v1/stats/spend", headers=hb).json()["byRepository"] == []
        assert c.get("/api/v1/teaching/overview", headers=hc).status_code == 403  # member
        assert c.get("/api/v1/teaching/overview/export", headers=hc).status_code == 403
        assert c.get("/api/v1/teaching/overview", headers=hb).json()["scope"] == "self"
        assert c.get("/api/v1/teaching/overview", headers=h).status_code == 200  # admin
        assert len(c.get("/api/v1/pull-requests", headers=hc).json()["data"]) == 2
        # repository totals: a student counts only their own pull requests, never the class
        from tests.integration.test_api_dashboard import _review

        _review(session, theirs, findings=[("high", "passed"), ("critical", "passed")])
        _review(session, mine, findings=[("low", "passed")])
        session.commit()
        repo = c.get("/api/v1/repositories", headers=hb).json()["data"][0]
        assert repo["pullRequestCount"] == 1
        assert repo["reviewCount"] == 1 and repo["findingCount"] == 1
        assert repo["openBySeverity"] == {"low": 1}
        same = c.get(f"/api/v1/repositories/{repo['id']}", headers=hb).json()
        assert same["openBySeverity"] == {"low": 1}
        member = c.get("/api/v1/repositories", headers=hc).json()["data"][0]
        assert member["reviewCount"] == 2 and member["findingCount"] == 3

    def test_18_stripe_invoice_before_the_link_is_retried_not_lost(self, env) -> None:
        c, session, _, _ = env
        _install(c, 101, "acme", ("alice", 1001), [(11, "acme/api")])
        now = int(time.time())
        invoice = {
            "id": "evt_inv1",
            "type": "invoice.paid",
            "created": now,
            "data": {"object": {"id": "in_1", "subscription": "sub_not_yet"}},
        }
        resp = _stripe(c, invoice)
        assert resp.status_code == 409
        assert session.scalar(select(func.count(BillingEvent.id))) == 0
        old = dict(invoice, id="evt_inv2", created=now - 2 * 3600)
        assert _stripe(c, old).json() == {"status": "ignored"}  # after the window: acked

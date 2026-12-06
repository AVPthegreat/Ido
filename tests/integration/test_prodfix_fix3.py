"""Regression tests for the third review of PR #39.

One class per finding; each test failed on the reviewed code and passes now.
Fake GitHub + fake LLM (no network, no model spend).
"""

from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import select

from ido.db.models_prodfix import IncidentStatus, ProductionIncident
from ido.fixes.service import apply_preview
from ido.prodfix.config import ProdfixRepoConfig
from ido.prodfix.events import parse_event
from ido.prodfix.keys import (
    ReplayCache,
    ReplayUnavailable,
    claim_delivery,
    sign,
    sign_sentry,
)
from ido.prodfix.policy import fix_target_problem, patch_construct_problems
from ido.prodfix.trust import (
    TrustCheck,
    freshness_check,
    origin_check,
    release_check,
)
from ido.prodfix.worker import merge_check
from tests.integration import test_prodfix_flow as flow
from tests.integration.test_prodfix_fix2 import SERVER_EVENT, _gates, _run
from tests.integration.test_prodfix_flow import (
    BASE,
    FIX_OUTPUT,
    GENERIC_ERROR,
    PRICING,
    REPO,
    _github,
    _ops,
    _setenv,
    on_main,
)

client = flow.client
prodfix_env = flow.prodfix_env

KEY = "pfk_testkey00001"  # the key id tests/integration/test_prodfix_flow._incident records


def _failed(incident: ProductionIncident) -> list[str]:
    return [n for n, ok in _gates(incident).items() if not ok]


def _sentry(project: Any = 42, **event: Any) -> dict:
    return {"data": {"event": {**SERVER_EVENT["data"]["event"], "project": project, **event}}}


def _origin(**kw: Any) -> dict:
    base = {
        "source": "generic",
        "scheme": "ido",
        "platform": "python",
        "sdk": "",
        "server_side": True,
        "authenticated": True,
        "key_id": KEY,
        "sentry_project": "",
    }
    return {**base, **kw}


# --- 1. HIGH: Sentry platform / sdk.name come from the event body -------------------------


class TestSentryNeverAutoMerges:
    def test_generic_webhook_signed_in_the_ido_scheme_is_trusted(self) -> None:
        assert origin_check(_origin()).ok

    @pytest.mark.parametrize(
        "change",
        [
            {"source": "sentry", "scheme": "sentry"},  # a Sentry delivery claiming python
            {"source": "sentry", "scheme": "ido"},  # a Sentry-shaped body, Ido scheme
            {"source": "generic", "scheme": "sentry"},  # generic body, Sentry signature
            {"scheme": ""},  # scheme unknown (not from the endpoint)
            {"authenticated": False},
            {"server_side": False},
        ],
    )
    def test_everything_else_is_pr_only(self, change: dict) -> None:
        assert not origin_check(_origin(**change)).ok

    def test_sentry_server_event_opens_a_pr_only(self, db_session, prodfix_env) -> None:
        _r, incident, gh, status = _run(db_session, _sentry())
        assert _ops(gh, "create_pull")
        assert _failed(incident) == ["trusted_origin"]
        assert "Sentry integration" in incident.evidence["trust"]["origin"]["detail"]
        assert status == IncidentStatus.needs_human.value and prodfix_env == []

    def test_generic_server_error_can_still_auto_merge(self, db_session, prodfix_env) -> None:
        _r, incident, _gh, status = _run(db_session)
        assert _failed(incident) == []
        assert status == IncidentStatus.pr_open.value

    def test_endpoint_records_the_scheme_and_key(self, client, db_session) -> None:
        url = f"/api/webhooks/errors/{client.sentry_key_id}"
        raw = json.dumps(GENERIC_ERROR).encode()
        # the generic body, but via the Sentry-scheme key: not the customer's server path
        r = client.c.post(url, content=raw, headers=sign_sentry(client.sentry_secret, raw))
        assert r.status_code == 202
        db_session.expire_all()
        origin = db_session.scalar(select(ProductionIncident)).evidence["origin"]
        assert origin["scheme"] == "sentry" and origin["key_id"] == client.sentry_key_id
        assert not origin_check(origin).ok

    def test_endpoint_ido_scheme_is_trusted(self, client, db_session) -> None:
        url = f"/api/webhooks/errors/{client.key_id}"
        raw = json.dumps(GENERIC_ERROR).encode()
        assert client.c.post(url, content=raw, headers=sign(client.secret, raw)).status_code == 202
        db_session.expire_all()
        origin = db_session.scalar(select(ProductionIncident)).evidence["origin"]
        assert origin["scheme"] == "ido" and origin_check(origin).ok

    @pytest.mark.parametrize(
        ("project", "want"), [(42, "42"), ("42", "42"), ({"id": 7}, "7"), ("x", ""), (True, "")]
    )
    def test_sentry_project_id_is_recorded(self, project: Any, want: str) -> None:
        assert parse_event(_sentry(project), repository=REPO).sentry_project == want


class TestSentryAllowlistRemoved:
    """Fourth review: the Sentry server-project allowlist was removed. A
    Sentry-scheme key's secret is readable in Sentry, so no Sentry error
    may ever auto-merge, whatever the project or an old env var says."""

    def test_setting_is_gone(self) -> None:
        from ido.core.config import Settings

        assert not hasattr(Settings(), "prodfix_sentry_server_projects")

    def test_server_side_sentry_origin_is_refused(self) -> None:
        o = _origin(source="sentry", scheme="sentry", sentry_project="42")
        assert not origin_check(o).ok
        assert not origin_check({**o, "source": "generic"}).ok  # sentry scheme alone
        assert not origin_check({**o, "scheme": "ido"}).ok  # sentry-shaped body alone

    def test_old_allowlist_env_var_is_ignored(self, db_session, monkeypatch) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_SENTRY_SERVER_PROJECTS", f"{KEY}:42")
        _r, incident, gh, status = _run(db_session, _sentry(42))
        assert _ops(gh, "create_pull")
        assert _failed(incident) == ["trusted_origin"]
        assert status == IncidentStatus.needs_human.value

    def test_stored_ok_origin_is_rejudged_at_merge_time(self, db_session) -> None:
        # an incident recorded while the allowlist existed (origin ok) must
        # not merge on that stored verdict
        repo, incident, gh, status = _run(db_session)
        assert status == IncidentStatus.pr_open.value
        evidence = dict(incident.evidence)
        evidence["origin"] = {**evidence["origin"], "source": "sentry", "scheme": "sentry"}
        incident.evidence = evidence
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")


# --- 2. MEDIUM: fix targets under tests/ or fixtures/ ------------------------------------


def _fix_in(path: str) -> tuple[dict, dict, dict]:
    """Error body, model output and extra files for the same bug living at `path`."""
    body = {
        **GENERIC_ERROR,
        "frames": [{"file": f"/srv/app/{path}", "line": 3, "function": "average_order_value"}],
    }
    fix = {
        **FIX_OUTPUT,
        "file_path": path,
        "patch": FIX_OUTPUT["patch"].replace("shop/pricing.py", path),
    }
    return body, fix, {path: PRICING}


class TestFixTargetInTests:
    @pytest.mark.parametrize(
        "path",
        [
            "tests/helpers.py",
            "test/util.py",
            "spec/support/money.js",
            "web/__tests__/cart.js",
            "shop/fixtures/orders.py",
            "app/testdata/x.go",
            "shop/test_pricing.py",
            "shop/pricing_test.py",
            "web/cart.test.ts",
            "web/cart.spec.js",
        ],
    )
    def test_test_code_is_refused(self, path: str) -> None:
        assert fix_target_problem(path) is not None

    @pytest.mark.parametrize("path", ["shop/pricing.py", "web/cart.js", "app/testimonials.py"])
    def test_application_code_passes(self, path: str) -> None:
        assert fix_target_problem(path) is None

    @pytest.mark.parametrize("path", ["tests/helpers.py", "shop/fixtures/orders.py"])
    def test_fix_in_a_test_tree_is_pr_only(self, db_session, prodfix_env, path: str) -> None:
        body, fix, extra = _fix_in(path)
        _r, incident, gh, status = _run(db_session, body, _github(extra=extra), fix=fix)
        assert _ops(gh, "create_pull")
        assert "fix_not_in_tests" in _failed(incident)
        assert status == IncidentStatus.needs_human.value and prodfix_env == []


# --- 3. MEDIUM: config modules and sensitive constructs ------------------------------------


class TestConfigModulesAndConstructs:
    @pytest.mark.parametrize(
        "path",
        [
            "docs/conf.py",
            "shop/urls.py",
            "shop/constants.py",
            "shop/wsgi.py",
            "asgi.py",
            "shop/middleware.py",
            "shop/cors.py",
            "shop/env.py",
            "shop/flags.py",
            "web/constants.js",
            "shop/config/limits.py",
            "shop/settings/base.py",
            "settings/prod.js",
            "web/middleware/auth.ts",
        ],
    )
    def test_config_modules_are_risky(self, path: str) -> None:
        assert ProdfixRepoConfig().risky(path) is not None

    @pytest.mark.parametrize("path", ["shop/pricing.py", "web/cart.js", "shop/report.py"])
    def test_ordinary_modules_are_not_risky(self, path: str) -> None:
        assert ProdfixRepoConfig().risky(path) is None

    @staticmethod
    def _patch(*lines: str) -> str:
        return "--- a/shop/pricing.py\n+++ b/shop/pricing.py\n@@ -1,1 +1,2 @@\n" + "\n".join(lines)

    @pytest.mark.parametrize(
        ("line", "what"),
        [
            ("+import math", "import"),
            ("-from decimal import Decimal", "import"),
            ("+from . import helpers", "import"),
            ("+const fs = require('fs')", "import"),
            ("+import { x } from './y'", "import"),
            ("+@app.route('/admin')", "decorator"),
            ("+    @staticmethod", "decorator"),
            ("+MAX_ORDERS = 10", "UPPER_CASE"),
            ("-TIMEOUT: int = 30", "UPPER_CASE"),
            ("+DEBUG |= True", "UPPER_CASE"),
            ("+export const API_URL = 'x'", "UPPER_CASE"),
        ],
    )
    def test_changed_lines_are_caught(self, line: str, what: str) -> None:
        problems = patch_construct_problems(self._patch(" def f():", line))
        assert problems and what in " ".join(problems)

    def test_ordinary_fix_has_no_problem(self) -> None:
        after = apply_preview(PRICING, FIX_OUTPUT["patch"])
        assert (
            patch_construct_problems(FIX_OUTPUT["patch"], "shop/pricing.py", PRICING, after) == []
        )
        # an indented upper-case local and a comparison are not module constants
        before = "def f(x):\n    return x\n"
        after = "def f(x):\n    LIMIT = 3\n    if x == 1:\n        return LIMIT\n    return x\n"
        patch = self._patch("+    LIMIT = 3", "+    if x == 1:", "+        return LIMIT")
        assert patch_construct_problems(patch, "shop/x.py", before, after) == []

    def test_without_the_file_contents_nothing_is_verified(self) -> None:
        problems = patch_construct_problems(FIX_OUTPUT["patch"], "shop/pricing.py")
        assert problems and "not available" in problems[0]

    def test_ruby_instance_variable_is_not_a_decorator(self) -> None:
        problems = patch_construct_problems(self._patch("+    @count = 0"), "app/cart.rb", "a", "b")
        assert not any("decorator" in p for p in problems)
        # but Ruby has no function-scope check (fourth review): PR only
        assert any("cannot check for function scope" in p for p in problems)

    def test_multiline_import_continuation_is_caught_by_the_syntax_tree(self) -> None:
        before = "from shop.money import (\n    round_half,\n)\n\ndef f():\n    return 1\n"
        after = "from shop.money import (\n    round_down,\n)\n\ndef f():\n    return 1\n"
        patch = self._patch("-    round_half,", "+    round_down,")
        assert not any("import" in p for p in patch_construct_problems(patch, "shop/x.py"))
        problems = patch_construct_problems(patch, "shop/x.py", before, after)
        assert "the fix changes an import" in problems

    def test_constant_continuation_line_is_caught_by_the_syntax_tree(self) -> None:
        before = "LIMITS = {\n    'a': 1,\n}\n"
        after = "LIMITS = {\n    'a': 100,\n}\n"
        problems = patch_construct_problems(
            self._patch("-    'a': 1,", "+    'a': 100,"), "shop/x.py", before, after
        )
        assert "the fix changes a module-level UPPER_CASE assignment" in problems

    def test_decorator_argument_change_is_caught(self) -> None:
        before = "@cache(ttl=60)\ndef f():\n    return 1\n"
        after = "@cache(\n    ttl=0)\ndef f():\n    return 1\n"
        problems = patch_construct_problems(self._patch("+    ttl=0)"), "shop/x.py", before, after)
        assert "the fix changes a decorator" in problems

    def test_fix_adding_an_import_is_pr_only(self, db_session, prodfix_env) -> None:
        patch = (
            "--- a/shop/pricing.py\n"
            "+++ b/shop/pricing.py\n"
            "@@ -1,3 +1,6 @@\n"
            "+import math\n"
            " def average_order_value(orders):\n"
            "+    if not orders:\n"
            "+        return 0.0\n"
            '     total = sum(o["amount"] for o in orders)\n'
            "     return total / len(orders)\n"
        )
        _r, incident, gh, status = _run(db_session, fix={**FIX_OUTPUT, "patch": patch})
        assert _ops(gh, "create_pull")
        assert _failed(incident) == ["no_sensitive_constructs"]
        assert "the fix changes an import" in incident.evidence["constructs"]["problems"]
        assert status == IncidentStatus.needs_human.value and prodfix_env == []

    def test_merge_check_refuses_an_incident_without_the_construct_check(self, db_session) -> None:
        repo, incident, gh, status = _run(db_session)
        assert status == IncidentStatus.pr_open.value
        incident.evidence = {k: v for k, v in incident.evidence.items() if k != "constructs"}
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")


# --- 4. MEDIUM: an old ancestor release ----------------------------------------------------

REL = "d" * 40
APP = "from shop.pricing import average_order_value\n" * 12  # app.py at BASE


def _old_release_github(*, behind: int | None = 3, app_at_release: str = APP):
    gh = _github(extra={f"shop/pricing.py@{REL}": PRICING, f"app.py@{REL}": app_at_release})
    on_main(gh, REL)
    cmp = gh._compares[f"{REL}...{BASE}"]  # noqa: SLF001
    if behind is None:
        cmp.pop("ahead_by", None)
    else:
        cmp["ahead_by"] = behind
    return gh


class TestReleaseFreshness:
    def test_recent_release_with_unchanged_frames_can_auto_merge(self, db_session) -> None:
        gh = _old_release_github(behind=50)
        _r, incident, _gh, status = _run(db_session, {**GENERIC_ERROR, "release": REL}, gh)
        assert _failed(incident) == []
        assert status == IncidentStatus.pr_open.value

    def test_release_too_far_behind_is_pr_only(self, db_session, prodfix_env) -> None:
        gh = _old_release_github(behind=51)
        _r, incident, gh, status = _run(db_session, {**GENERIC_ERROR, "release": REL}, gh)
        assert _ops(gh, "create_pull")
        assert _failed(incident) == ["release_fresh"]
        assert "51 commits behind" in incident.evidence["trust"]["fresh"]["detail"]
        assert status == IncidentStatus.needs_human.value and prodfix_env == []

    def test_limit_is_configurable(self, db_session, monkeypatch) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_RELEASE_MAX_BEHIND", "2")
        gh = _old_release_github(behind=3)
        _r, incident, _gh, _status = _run(db_session, {**GENERIC_ERROR, "release": REL}, gh)
        assert _failed(incident) == ["release_fresh"]

    def test_frame_file_changed_since_the_release_is_pr_only(self, db_session) -> None:
        # app.py (a frame, not the fixed file) differs between release and head
        gh = _old_release_github(app_at_release="x\n" * 12)
        _r, incident, _gh, status = _run(db_session, {**GENERIC_ERROR, "release": REL}, gh)
        assert _failed(incident) == ["release_fresh"]
        assert "app.py" in incident.evidence["trust"]["fresh"]["detail"]
        assert status == IncidentStatus.needs_human.value

    def test_unknown_distance_is_pr_only(self, db_session) -> None:
        gh = _old_release_github(behind=None)
        _r, incident, _gh, _status = _run(db_session, {**GENERIC_ERROR, "release": REL}, gh)
        assert _failed(incident) == ["release_fresh"]

    def test_release_check_reports_the_distance(self) -> None:
        gh = _old_release_github(behind=7)
        assert release_check(gh, REPO, REL, BASE).behind == 7
        assert release_check(gh, REPO, BASE, BASE).behind == 0

    def test_freshness_check(self) -> None:
        ok = TrustCheck(True, "", REL, 3)
        assert freshness_check(ok, 50, []).ok
        assert not freshness_check(ok, 2, []).ok
        assert not freshness_check(ok, 50, ["app.py"]).ok
        assert not freshness_check(TrustCheck(True, "", REL, -1), 50, []).ok
        assert not freshness_check(TrustCheck(False, "x"), 50, []).ok


# --- 5. LOW: a Redis failure on the second key leaves the first claim -------------------------


class _FailsOnSecond(ReplayCache):
    def __init__(self) -> None:
        super().__init__()
        self.calls = 0
        self.down = True

    def first_time(self, key: str) -> bool:
        self.calls += 1
        if self.down and self.calls == 2:
            raise ReplayUnavailable("ConnectionError")
        return super().first_time(key)


class TestPartialClaimRelease:
    def test_first_claim_is_released_when_the_second_fails(self) -> None:
        store = _FailsOnSecond()
        with pytest.raises(ReplayUnavailable):
            claim_delivery(store, ["sig:1", "delivery:a"])
        store.down = False
        # the sender's retry of the same delivery is accepted, not a "replay"
        assert claim_delivery(store, ["sig:1", "delivery:a"]) is True
        assert claim_delivery(store, ["sig:1", "delivery:a"]) is False

    def test_a_replay_keeps_its_claims(self) -> None:
        store = ReplayCache()
        assert claim_delivery(store, ["sig:1"]) is True
        assert claim_delivery(store, ["sig:1", "delivery:b"]) is False
        assert claim_delivery(store, ["sig:2", "delivery:b"]) is False


# --- 6. LOW: replay TTL shorter than the signature window ---------------------------------------


class TestReplayTtl:
    @pytest.mark.parametrize(
        ("ttl", "max_age", "want"), [(600, 300, 600), (60, 300, 600), (900, 300, 900), (1, 0, 1)]
    )
    def test_effective_ttl_covers_the_signature_window(self, ttl, max_age, want) -> None:
        from ido.core.config import Settings

        s = Settings(prodfix_replay_ttl_seconds=ttl, prodfix_signature_max_age_seconds=max_age)
        assert s.prodfix_replay_ttl_effective() == want
        assert s.prodfix_replay_ttl_effective() >= max(ttl, max_age)

    def test_endpoint_uses_the_effective_ttl(self, monkeypatch) -> None:
        from ido.api.routers import prodfix as router
        from tests.integration.test_prodfix_fix2 import FakeRedis

        _setenv(monkeypatch, "IDO_PRODFIX_REPLAY_TTL_SECONDS", "30")
        router.set_replay_store(None)
        monkeypatch.setattr("redis.Redis.from_url", lambda url, **kw: FakeRedis())
        store = router.replay_store()
        assert store.ttl == 600  # type: ignore[attr-defined]
        router.set_replay_store(None)

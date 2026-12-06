"""Regression tests for the second security review of PR #39.

One class per finding; each test failed on the reviewed code and passes now.
Fake GitHub + fake LLM (no network, no model spend); the shadowing proof
runs the REAL shared jail when it is available.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from ido.db.models_prodfix import IncidentStatus, ProductionIncident
from ido.fixes.paths import repo_path_problem
from ido.prodfix.config import parse_prodfix_config
from ido.prodfix.events import EventError, classify_origin, parse_event
from ido.prodfix.keys import (
    RedisReplayCache,
    ReplayCache,
    ReplayUnavailable,
    claim_delivery,
    sign,
    sign_sentry,
)
from ido.prodfix.policy import auto_merge_path_problem, ci_state
from ido.prodfix.prove import prove_fix
from ido.prodfix.sandbox import RunResult
from ido.prodfix.testpaths import regression_test_path_problem, shadowing_problem
from ido.prodfix.testvet import vet_regression_test
from ido.prodfix.trust import release_check
from ido.prodfix.worker import merge_check, process_incident
from ido.proof.vet import RepoIndex
from tests.integration import test_prodfix_flow as flow
from tests.integration.test_prodfix_flow import (
    BASE,
    FIX_COMMIT,
    FIX_OUTPUT,
    GENERIC_ERROR,
    GHA,
    PRICING,
    REGRESSION_TEST,
    REPO,
    _deps,
    _github,
    _incident,
    _ops,
    _repo,
    on_main,
)

client = flow.client
prodfix_env = flow.prodfix_env


def _gates(incident: ProductionIncident) -> dict[str, bool]:
    return {g["name"]: g["ok"] for g in incident.decision["gates"]}


def _run(db_session, body: dict | None = None, gh=None, *, authenticated: bool = True, **kw):
    repo = _repo(db_session)
    incident = _incident(db_session, body, authenticated=authenticated)
    gh = gh or _github()
    status = process_incident(db_session, incident, repo, _deps(gh, **kw))
    return repo, incident, gh, status


# --- 1. HIGH: a test file that shadows pytest (or any module) ----------------------------


class TestShadowingNames:
    @pytest.mark.parametrize(
        "path",
        [
            "pytest.py",
            "tests/pytest.py",
            "tests/conftest.py",
            "tests/sitecustomize.py",
            "tests/usercustomize.py",
            "tests/__init__.py",
            "tests/setup.py",
            "tests/manage.py",
            "tests/settings.py",
            "tests/test.py",
            "tests/json.py",
            "tests/x.pth",
            "tests/httpx.py",  # an installed top-level package
        ],
    )
    def test_shadowing_test_paths_are_refused(self, path: str) -> None:
        assert regression_test_path_problem(path) is not None

    @pytest.mark.parametrize(
        "path",
        ["app/json.py", "shop/decimal.py", "x/pytest.py", "a/b.pth", "lib/httpx.py", "__init__.py"],
    )
    def test_shadowing_fix_paths_are_never_auto_merged(self, path: str) -> None:
        assert shadowing_problem(path) is not None
        assert auto_merge_path_problem(path) is not None

    @pytest.mark.parametrize(
        "path",
        [
            "tests/test_pricing.py",
            "tests/unit/pricing_test.py",
            "test/cart.test.js",
            "web/__tests__/cart.test.ts",
        ],
    )
    def test_conventional_test_names_under_a_tests_dir_pass(self, path: str) -> None:
        assert regression_test_path_problem(path) is None

    @pytest.mark.parametrize(
        "path", ["test_pricing.py", "shop/test_pricing.py", "tests/pricing.py", "tests/cart.js"]
    )
    def test_test_naming_and_location_are_required(self, path: str) -> None:
        assert regression_test_path_problem(path) is not None

    def test_ordinary_app_files_are_not_shadowing(self) -> None:
        assert shadowing_problem("shop/pricing.py") is None
        assert shadowing_problem("web/cart.js") is None

    def test_pytest_py_regression_test_opens_no_pr(self, db_session) -> None:
        # before: tests/pytest.py passed the "named like a test" check, faked
        # fails-before / passes-after, and after a merge made every CI
        # `python -m pytest` import it and exit 0
        fake = "import sys\nprint('ZeroDivisionError')\nsys.exit(0)\n"
        fix = {**FIX_OUTPUT, "test_path": "tests/pytest.py", "test_code": fake}
        _repo_, incident, gh, status = _run(db_session, fix=fix)
        assert status == IncidentStatus.failed.value
        assert "pytest" in (incident.error or "")
        assert not _ops(gh, "create_pull") and not _ops(gh, "create_ref")

    def test_fix_to_a_shadowing_file_is_pr_only(self, db_session) -> None:
        body = {
            **GENERIC_ERROR,
            "frames": [{"file": "/srv/app/shop/decimal.py", "line": 3, "function": "aov"}],
        }
        gh = _github(extra={"shop/decimal.py": flow.PRICING})
        fix = {
            **FIX_OUTPUT,
            "file_path": "shop/decimal.py",
            "patch": flow.FIX_PATCH.replace("shop/pricing.py", "shop/decimal.py"),
            "test_code": REGRESSION_TEST.replace("shop.pricing", "shop.decimal"),
        }
        _r, incident, gh, status = _run(db_session, body, gh, fix=fix)
        assert _ops(gh, "create_pull")  # the PR is still opened for a human
        assert _gates(incident)["source_files_only"] is False
        assert status == IncidentStatus.needs_human.value


# --- 2. HIGH: forged frames / release through a public (client-side) DSN ------------------


BROWSER_EVENT = {
    "data": {
        "event": {
            "platform": "javascript",
            "sdk": {"name": "sentry.javascript.browser", "version": "8.0.0"},
            "release": BASE,
            "exception": {
                "values": [
                    {
                        "type": "ZeroDivisionError",
                        "value": "division by zero",
                        "stacktrace": {
                            "frames": [
                                {
                                    "filename": "/srv/app/shop/pricing.py",
                                    "lineno": 3,
                                    "function": "average_order_value",
                                    "in_app": True,
                                }
                            ]
                        },
                    }
                ]
            },
        }
    }
}
SERVER_EVENT = {
    "data": {
        "event": {
            **BROWSER_EVENT["data"]["event"],
            "platform": "python",
            "sdk": {"name": "sentry.python.flask"},
        }
    }
}


class TestUntrustedOrigin:
    @pytest.mark.parametrize(
        ("platform", "sdk", "server"),
        [
            ("python", "sentry.python", True),
            ("node", "sentry.javascript.node", True),
            ("go", "sentry.go", True),
            ("javascript", "sentry.javascript.browser", False),
            ("javascript", "sentry.javascript.react", False),
            ("node", "sentry.javascript.nextjs", False),  # ships a client bundle too
            ("node", "sentry.javascript.browser", False),
            ("java", "sentry.java.android", False),
            ("cocoa", "sentry.cocoa", False),
            ("", "", False),
            ("python", "", True),
        ],
    )
    def test_classify_origin(self, platform: str, sdk: str, server: bool) -> None:
        assert classify_origin(platform, sdk) is server

    def test_browser_sdk_event_is_pr_only_even_with_full_evidence(
        self, db_session, prodfix_env
    ) -> None:
        _r, incident, gh, status = _run(db_session, BROWSER_EVENT)
        assert _ops(gh, "create_pull")
        gates = _gates(incident)
        assert gates["trusted_origin"] is False
        assert [n for n, ok in gates.items() if not ok] == ["trusted_origin"]
        assert status == IncidentStatus.needs_human.value
        assert prodfix_env == []  # no merge check is ever scheduled

    def test_server_sdk_event_via_sentry_is_pr_only(self, db_session, prodfix_env) -> None:
        # third review: a Sentry event's platform / sdk are written by its
        # sender, so the Sentry integration never auto-merges (Ted, 6 Dec)
        _r, incident, _gh, status = _run(db_session, SERVER_EVENT)
        gates = _gates(incident)
        assert [n for n, ok in gates.items() if not ok] == ["trusted_origin"]
        assert status == IncidentStatus.needs_human.value
        assert prodfix_env == []

    def test_generic_event_without_platform_is_pr_only(self, db_session) -> None:
        body = {k: v for k, v in GENERIC_ERROR.items() if k != "platform"}
        _r, incident, _gh, status = _run(db_session, body)
        assert _gates(incident)["trusted_origin"] is False
        assert status == IncidentStatus.needs_human.value

    def test_unauthenticated_payload_is_pr_only(self, db_session) -> None:
        _r, incident, _gh, status = _run(db_session, authenticated=False)
        assert _gates(incident)["trusted_origin"] is False
        assert status == IncidentStatus.needs_human.value

    def test_merge_check_rereads_the_origin_gate(self, db_session) -> None:
        repo, incident, gh, status = _run(db_session)
        assert status == IncidentStatus.pr_open.value
        incident.evidence = {
            **incident.evidence,
            "trust": {**incident.evidence["trust"], "origin": {"ok": False, "detail": "x"}},
        }
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")

    def test_endpoint_marks_signed_deliveries_authenticated(self, client, db_session) -> None:
        raw = json.dumps(SERVER_EVENT).encode()
        url = f"/api/webhooks/errors/{client.sentry_key_id}"
        assert (
            client.c.post(
                url, content=raw, headers=sign_sentry(client.sentry_secret, raw)
            ).status_code
            == 202
        )
        db_session.expire_all()
        incident = db_session.scalar(select(ProductionIncident))
        origin = incident.evidence["origin"]
        assert origin["authenticated"] is True and origin["server_side"] is True
        assert origin["platform"] == "python" and origin["sdk"] == "sentry.python.flask"

    def test_parse_event_alone_is_never_authenticated(self) -> None:
        err = parse_event(SERVER_EVENT, repository=REPO)
        assert err.authenticated is False and err.origin()["authenticated"] is False


class TestReleaseAndFrames:
    def test_release_not_in_the_repository_is_refused(self, db_session) -> None:
        body = {**GENERIC_ERROR, "release": "e" * 40}  # compare answers 404
        _r, incident, gh, status = _run(db_session, body)
        assert status == IncidentStatus.failed.value
        assert "not found" in (incident.error or "")
        assert not _ops(gh, "create_pull")
        # nothing was read at the unverified sha
        assert not [c for c in _ops(gh, "get_file_contents") if c["ref"] == "e" * 40]

    @pytest.mark.parametrize("status_", ["behind", "diverged"])
    def test_release_not_on_the_default_branch_is_refused(self, db_session, status_) -> None:
        gh = _github()
        rel = "f" * 40
        gh._compares[f"{rel}...{BASE}"] = {  # noqa: SLF001
            "status": status_,
            "base_commit": {"sha": rel},
            "merge_base_commit": {"sha": "0" * 40},
        }
        _r, incident, gh, status = _run(db_session, {**GENERIC_ERROR, "release": rel}, gh)
        assert status == IncidentStatus.failed.value
        assert "not on the default branch" in (incident.error or "")

    def test_ancestor_release_is_verified_and_used(self, db_session) -> None:
        rel = "d" * 40
        app = "from shop.pricing import average_order_value\n" * 12  # unchanged since
        gh = _github(extra={f"shop/pricing.py@{rel}": flow.PRICING, f"app.py@{rel}": app})
        on_main(gh, rel)
        _r, incident, gh, status = _run(db_session, {**GENERIC_ERROR, "release": rel}, gh)
        assert _gates(incident)["release_verified"] is True
        assert incident.evidence["deployed_sha"] == rel
        assert status == IncidentStatus.pr_open.value

    def test_short_release_resolves_to_the_full_sha(self) -> None:
        gh = _github()
        on_main(gh, "d" * 40)
        gh._compares["ddddddd..." + BASE] = gh._compares[f"{'d' * 40}...{BASE}"]  # noqa: SLF001
        check = release_check(gh, REPO, "ddddddd", BASE)
        assert check.ok and check.sha == "d" * 40

    def test_no_release_is_pr_only(self, db_session) -> None:
        body = {k: v for k, v in GENERIC_ERROR.items() if k != "release"}
        _r, incident, _gh, status = _run(db_session, body)
        assert _gates(incident)["release_verified"] is False
        assert status == IncidentStatus.needs_human.value

    def test_frame_line_that_does_not_exist_is_pr_only(self, db_session) -> None:
        body = {
            **GENERIC_ERROR,
            "frames": [
                *GENERIC_ERROR["frames"][:1],
                {"file": "/srv/app/app.py", "line": 999, "function": "report"},
            ],
        }
        _r, incident, _gh, status = _run(db_session, body)
        gates = _gates(incident)
        assert gates["frames_verified"] is False
        assert "app.py:999" in incident.evidence["trust"]["frames"]["detail"]
        assert status == IncidentStatus.needs_human.value

    def test_frame_file_that_does_not_exist_is_pr_only(self, db_session) -> None:
        body = {
            **GENERIC_ERROR,
            "frames": [
                *GENERIC_ERROR["frames"][:1],
                {"file": "/srv/app/shop/nothing.py", "line": 1, "function": "f"},
            ],
        }
        _r, incident, _gh, status = _run(db_session, body)
        assert _gates(incident)["frames_verified"] is False
        assert status == IncidentStatus.needs_human.value


# --- 3. MEDIUM: the regression test goes through dd-proof's vetting ----------------------


class TestRegressionTestVetting:
    # the head tree the test resolves against (a bare module-name set fails closed)
    REPO_MODULES = RepoIndex.from_files({"shop/__init__.py": "", "shop/pricing.py": PRICING})

    def _vet(self, code: str, test_path: str = "tests/test_p.py", fix: str = "shop/pricing.py"):
        return vet_regression_test(
            code, test_path=test_path, fix_path=fix, repo_modules=self.REPO_MODULES
        )

    def test_behaviour_test_passes(self) -> None:
        assert self._vet(REGRESSION_TEST) == ""

    @pytest.mark.parametrize(
        "code",
        [
            "def test_x():\n    assert 'if not orders' in open('shop/pricing.py').read()\n",
            "import inspect\nfrom shop import pricing\n\ndef test_x():\n"
            "    assert 'if not' in inspect.getsource(pricing)\n",
            "from shop import pricing\n\ndef test_x():\n"
            "    assert 'if not' in pricing.linecache.getlines('x')[1]\n",
            "from shop import pricing\n\ndef test_x():\n    assert pricing.__file__\n",
            "from shop import pricing\n\ndef test_x():\n"
            "    assert pricing.average_order_value.__code__.co_filename\n",
            "def test_x():\n    path = 'shop/' + 'pricing.py'\n    assert path\n",
            "import os\n\ndef test_x():\n    assert os.path.exists('shop')\n",
            "from shop import pricing\n\ndef test_x():\n    assert pricing.tokenize.open\n",
        ],
    )
    def test_source_reading_tests_are_refused(self, code: str) -> None:
        assert self._vet(code) != ""

    def test_js_parent_import_inside_the_repo_is_allowed(self) -> None:
        code = (
            "import { test } from 'node:test';\n"
            "import assert from 'node:assert/strict';\n"
            "import { total } from '../web/cart.js';\n"
            "test('empty', () => { assert.strictEqual(total([]), 0); });\n"
        )
        assert self._vet(code, "tests/cart.test.js", "web/cart.js") == ""

    @pytest.mark.parametrize(
        "body",
        [
            "assert.ok(total.toString().includes('length'));",
            "assert.ok(String(total).includes('length'));",
            "assert.ok(('' + total).includes('length'));",
            "assert.ok(`${total}`.includes('length'));",
            "assert.ok([total].join('').includes('length'));",
            "assert.ok(total == 'x');",
            "assert.ok('web/cart.js');",
        ],
    )
    def test_js_source_coercion_is_refused(self, body: str) -> None:
        code = (
            "import { test } from 'node:test';\n"
            "import assert from 'node:assert/strict';\n"
            "import { total } from '../web/cart.js';\n"
            f"test('x', () => {{ {body} }});\n"
        )
        assert self._vet(code, "tests/cart.test.js", "web/cart.js") != ""

    def test_js_import_escaping_the_repo_is_refused(self) -> None:
        code = "import { x } from '../../../etc/x.js';\n"
        assert self._vet(code, "tests/cart.test.js", "web/cart.js") != ""

    def test_prove_fix_records_the_vetting(self, tmp_path: Path) -> None:
        import io
        import tarfile

        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w:gz") as tar:
            files = {"shop/__init__.py": b"", "shop/pricing.py": PRICING.encode()}
            for name, data in files.items():
                info = tarfile.TarInfo(f"top/{name}")
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))

        def runner(argv: list[str], cwd: Path) -> RunResult:
            return RunResult(1, "ZeroDivisionError", False, "process")

        bad = "def test_x():\n    assert 'x' in open('shop/pricing.py').read()\n"
        for code, vetted in ((REGRESSION_TEST, True), (bad, False)):
            proof = prove_fix(
                buf.getvalue(),
                fix_path="shop/pricing.py",
                fixed_content="def average_order_value(orders):\n    return 0.0\n",
                test_path="tests/test_p.py",
                test_code=code,
                error_type="ZeroDivisionError",
                test_command=[],
                runner=runner,
            )
            assert proof.test_vetted is vetted, proof.vet_problem

    def test_unvetted_test_blocks_auto_merge(self, db_session, prodfix_env) -> None:
        reads = (
            "from shop.pricing import average_order_value\n\n\n"
            "def test_fixed():\n"
            "    assert 'if not orders' in open('shop/pricing.py').read()\n"
        )
        fix = {**FIX_OUTPUT, "test_code": reads}
        _r, incident, gh, status = _run(db_session, fix=fix)
        gates = _gates(incident)
        assert gates["test_vetted"] is False
        assert [n for n, ok in gates.items() if not ok] == ["test_vetted"]
        assert status == IncidentStatus.needs_human.value and prodfix_env == []
        assert "regression test vetted" in _ops(gh, "create_pull")[0]["body"]


# --- 4. LOW: replay cache shared across workers (Redis), dedupe on delivery id ---------


class FakeRedis:
    """The two Redis calls the replay cache makes, with TTLs recorded."""

    def __init__(self, *, down: bool = False) -> None:
        self.data: dict[str, Any] = {}
        self.ttls: dict[str, int] = {}
        self.down = down

    def set(self, key: str, value: Any, *, nx: bool = False, ex: int | None = None):
        if self.down:
            raise ConnectionError("redis down")
        if nx and key in self.data:
            return None
        self.data[key] = value
        if ex is not None:
            self.ttls[key] = ex
        return True

    def delete(self, key: str) -> int:
        return 1 if self.data.pop(key, None) is not None else 0


class TestSharedReplayCache:
    def test_two_workers_share_one_cache_with_a_ten_minute_ttl(self) -> None:
        redis = FakeRedis()
        worker_a, worker_b = RedisReplayCache(redis), RedisReplayCache(redis)
        assert worker_a.first_time("sig:k:abc") is True
        assert worker_b.first_time("sig:k:abc") is False  # the other worker sees it
        assert set(redis.ttls.values()) == {600}
        assert all("abc" not in k for k in redis.data)  # keys are hashed
        worker_b.forget("sig:k:abc")
        assert worker_a.first_time("sig:k:abc") is True

    def test_redis_down_raises(self) -> None:
        with pytest.raises(ReplayUnavailable):
            RedisReplayCache(FakeRedis(down=True)).first_time("x")

    def test_claim_needs_every_key_new(self) -> None:
        store = ReplayCache()
        assert claim_delivery(store, ["sig:1", "delivery:a"]) is True
        assert claim_delivery(store, ["sig:2", "delivery:a"]) is False  # same delivery id
        assert claim_delivery(store, ["sig:1"]) is False

    def test_redated_delivery_with_the_same_id_is_refused(self, client) -> None:
        raw = json.dumps(GENERIC_ERROR).encode()
        url = f"/api/webhooks/errors/{client.key_id}"
        now = int(time.time())
        first = {**sign(client.secret, raw, now), "X-Ido-Delivery": "d-1"}
        again = {**sign(client.secret, raw, now - 5), "X-Ido-Delivery": "d-1"}
        assert client.c.post(url, content=raw, headers=first).status_code == 202
        assert client.c.post(url, content=raw, headers=again).status_code == 409

    def test_sentry_request_id_is_deduped(self, client) -> None:
        url = f"/api/webhooks/errors/{client.sentry_key_id}"
        one = json.dumps(SERVER_EVENT).encode()
        two = json.dumps({**SERVER_EVENT, "action": "triggered"}).encode()
        h1 = {**sign_sentry(client.sentry_secret, one), "Request-ID": "r-1"}
        h2 = {**sign_sentry(client.sentry_secret, two), "Request-ID": "r-1"}
        assert client.c.post(url, content=one, headers=h1).status_code == 202
        assert client.c.post(url, content=two, headers=h2).status_code == 409

    def test_redis_down_refuses_the_delivery(self, client) -> None:
        from ido.api.routers.prodfix import set_replay_store

        set_replay_store(RedisReplayCache(FakeRedis(down=True)))
        assert client.post(GENERIC_ERROR).status_code == 503
        assert client.enqueued == []

    def test_endpoint_uses_redis_by_default(self, monkeypatch) -> None:
        from ido.api.routers import prodfix as router

        router.set_replay_store(None)
        built: list[str] = []
        monkeypatch.setattr(
            "redis.Redis.from_url", lambda url, **kw: built.append(url) or FakeRedis()
        )
        store = router.replay_store()
        assert isinstance(store, RedisReplayCache) and store.ttl == 600 and built
        router.set_replay_store(None)


# --- 5. LOW: anchored path / repository patterns --------------------------------------------


class TestFullmatch:
    @pytest.mark.parametrize("path", ["shop/pricing.py\n", "tests/test_x.py\n", "a.py\nb"])
    def test_trailing_newline_paths_are_refused(self, path: str) -> None:
        assert repo_path_problem(path) is not None

    def test_repository_with_trailing_newline_is_refused(self) -> None:
        with pytest.raises(EventError):
            parse_event(GENERIC_ERROR, repository="acme/shop\n")


# --- 6. LOW: required checks only count from the expected app ------------------------------


OTHER_APP = {"id": 999, "slug": "someone-elses-app"}


def _run_of(app: dict, conclusion: str = "success") -> dict:
    return {"name": "ci", "status": "completed", "conclusion": conclusion, "app": app}


class TestRequiredCheckApps:
    def test_same_name_check_from_another_app_is_ignored(self) -> None:
        assert ci_state([_run_of(OTHER_APP)], [], ["ci"]).state == "pending"
        assert ci_state([_run_of(OTHER_APP, "failure"), _run_of(GHA)], [], ["ci"]).state == "green"
        assert ci_state([{**_run_of(GHA), "app": None}], [], ["ci"]).state == "pending"

    def test_app_id_or_slug_is_configurable(self) -> None:
        assert ci_state([_run_of(OTHER_APP)], [], ["ci"], {"999"}).state == "green"
        assert ci_state([_run_of(OTHER_APP)], [], ["ci"], {"someone-elses-app"}).state == "green"
        assert ci_state([_run_of(GHA)], [], ["ci"], {"999"}).state == "pending"

    def test_status_counts_only_from_a_listed_creator(self) -> None:
        st = {"context": "ci", "state": "success", "creator": {"login": "random-user"}}
        assert ci_state([], [st], ["ci"]).state == "pending"
        assert ci_state([], [{**st, "creator": None}], ["ci"], {"random-user"}).state == "pending"
        assert ci_state([], [st], ["ci"], {"random-user"}).state == "green"

    def test_repo_config_overrides_the_server_default(self) -> None:
        cfg = parse_prodfix_config("prodfix:\n  required_check_apps: [My-CI, '42']\n")
        assert cfg.check_apps("github-actions") == frozenset({"my-ci", "42"})
        assert parse_prodfix_config(None).check_apps("github-actions, 15368") == frozenset(
            {"github-actions", "15368"}
        )

    def test_merge_waits_when_only_another_app_reported_ci(self, db_session, prodfix_env) -> None:
        repo, incident, gh, status = _run(db_session)
        assert status == IncidentStatus.pr_open.value
        gh.check_runs_by_sha[FIX_COMMIT] = [_run_of(OTHER_APP)]
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.pr_open.value
        assert not _ops(gh, "merge_pull")  # still waiting for the expected app
        gh.check_runs_by_sha[FIX_COMMIT] = [_run_of(OTHER_APP), _run_of(GHA)]
        gh._file_contents[f"shop/pricing.py@merge-of-{FIX_COMMIT[:12]}"] = flow.FIXED_PRICING  # noqa: SLF001
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.merged.value

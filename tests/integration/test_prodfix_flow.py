"""Production error -> fix PR -> guarded auto-merge, end to end on fakes.

Fake GitHub (ido.github.fake) + fake LLM (ido.llm.client.FakeLLM): no network,
no model spend. The happy path runs the REAL sandbox (pytest in a subprocess)
on a planted bug; the blocking cases use a scripted runner to stay fast.
"""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from ido.db.models import AuditEvent, Installation, Repository
from ido.db.models_prodfix import IncidentStatus, ProductionIncident
from ido.github.client import GitHubError
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from ido.prodfix.events import parse_event
from ido.prodfix.intake import record_error, sign
from ido.prodfix.prove import default_runner
from ido.prodfix.sandbox import RunResult
from ido.prodfix.worker import Deps, merge_check, process_incident

REPO = "acme/shop"
BASE = "b" * 40
DEPLOYED = BASE
SUSPECT = "5" * 40
SECRET = "prodfix-test-secret"

PRICING = (
    "def average_order_value(orders):\n"
    '    total = sum(o["amount"] for o in orders)\n'
    "    return total / len(orders)\n"
)
BILLING = PRICING  # same bug, but in a risky (payments) path
EXISTING_TEST = (
    "from shop.pricing import average_order_value\n"
    "\n"
    "\n"
    "def test_average():\n"
    '    assert average_order_value([{"amount": 10}, {"amount": 20}]) == 15\n'
)
AUTO_YML = (
    "prodfix:\n"
    "  auto_merge: true\n"
    '  test_command: "python -m pytest -q -p no:cacheprovider tests"\n'
    "  required_checks: [ci]\n"
)

FIX_PATCH = (
    "--- a/shop/pricing.py\n"
    "+++ b/shop/pricing.py\n"
    "@@ -1,3 +1,5 @@\n"
    " def average_order_value(orders):\n"
    "+    if not orders:\n"
    "+        return 0.0\n"
    '     total = sum(o["amount"] for o in orders)\n'
    "     return total / len(orders)\n"
)
REGRESSION_TEST = (
    "from shop.pricing import average_order_value\n"
    "\n"
    "\n"
    "def test_empty_orders_do_not_crash():\n"
    "    assert average_order_value([]) == 0.0\n"
)
FIX_OUTPUT = {
    "root_cause": "An empty order list reaches len(orders) == 0 on line 3.",
    "file_path": "shop/pricing.py",
    "patch": FIX_PATCH,
    "test_path": "tests/test_prodfix_pricing.py",
    "test_code": REGRESSION_TEST,
    "confidence": 0.9,
}
AGREE = {"agrees": True, "reason": "Guards the empty list that caused the division."}

GENERIC_ERROR = {
    "repository": REPO,
    "error_type": "ZeroDivisionError",
    "message": "division by zero",
    "release": DEPLOYED,
    "environment": "production",
    "frames": [
        {"file": "/srv/app/shop/pricing.py", "line": 3, "function": "average_order_value"},
        {"file": "/srv/app/app.py", "line": 9, "function": "report"},
        {"file": "/usr/lib/python3.12/site-packages/flask/app.py", "line": 1, "function": "x"},
    ],
}

# FakeGitHubClient's deterministic commit sha for a branch created from BASE
FIX_COMMIT = f"commit-for-tree-for-tree-{BASE[:8]}"


@pytest.fixture(autouse=True)
def prodfix_env(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, int]]:
    from ido.core.config import get_settings

    monkeypatch.setenv("IDO_PRODFIX_ENABLED", "true")
    monkeypatch.setenv("IDO_PRODFIX_WEBHOOK_SECRET", SECRET)
    monkeypatch.setenv("IDO_PRODFIX_SANDBOX_REQUIRE_NETNS", "false")
    get_settings.cache_clear()
    scheduled: list[tuple[str, int]] = []
    monkeypatch.setattr(
        "ido.queue.enqueue.enqueue_prodfix_merge_check",
        lambda incident_id, delay: scheduled.append((incident_id, delay)) or "job",
    )
    return scheduled


def _setenv(monkeypatch: pytest.MonkeyPatch, key: str, value: str) -> None:
    from ido.core.config import get_settings

    monkeypatch.setenv(key, value)
    get_settings.cache_clear()


def _repo(db_session) -> Repository:
    inst = Installation(installation_id=1, account_login="acme")
    db_session.add(inst)
    db_session.flush()
    repo = Repository(
        github_repo_id=10, installation_id=inst.id, full_name=REPO, default_branch="main"
    )
    db_session.add(repo)
    db_session.commit()
    return repo


def _github(*, ido_yml: str = AUTO_YML, extra: dict | None = None) -> FakeGitHubClient:
    files = {
        "shop/__init__.py": "",
        "shop/pricing.py": PRICING,
        "shop/billing.py": BILLING,
        "app.py": "from shop.pricing import average_order_value\n" * 12,
        "tests/test_pricing.py": EXISTING_TEST,
        ".ido.yml": ido_yml,
        **(extra or {}),
    }
    gh = FakeGitHubClient(
        file_contents=files,
        pull={"state": "open", "merged": False, "head": {"sha": FIX_COMMIT}},
    )
    gh.branch_heads = {"main": BASE}
    gh.blame = {"shop/pricing.py:3": SUSPECT}
    gh.pulls_by_commit = {
        SUSPECT: [{"number": 7, "title": "Add AOV report", "merged_at": "2026-12-01"}]
    }
    gh.check_runs_by_sha = {
        FIX_COMMIT: [{"name": "ci", "status": "completed", "conclusion": "success"}]
    }
    return gh


def _incident(db_session, body: dict | None = None) -> ProductionIncident:
    err = parse_event(body or GENERIC_ERROR)
    return record_error(db_session, err, max_per_repo_day=5).incident


def _scripted_runner(before_rc: int = 1, after_rc: int = 0, tests_rc: int = 0):
    results = [
        RunResult(before_rc, "E   ZeroDivisionError: division by zero", False, "process"),
        RunResult(after_rc, "1 passed", False, "process"),
        RunResult(tests_rc, "2 passed", False, "process"),
    ]
    calls: list[list[str]] = []

    def run(argv: list[str], cwd: Path) -> RunResult:
        calls.append(argv)
        return results[min(len(calls) - 1, 2)]

    run.calls = calls  # type: ignore[attr-defined]
    return run


def _deps(gh, *, fix=FIX_OUTPUT, verdict=AGREE, runner=None) -> Deps:
    return Deps(
        github=gh,
        fix_llm=FakeLLM([fix]),
        verify_llm=FakeLLM([verdict]),
        runner=runner or _scripted_runner(),
    )


def _ops(gh: FakeGitHubClient, op: str) -> list[dict]:
    return [c for c in gh.calls if c["op"] == op]


def _actions(db_session) -> list[str]:
    return [e.action for e in db_session.scalars(select(AuditEvent).order_by(AuditEvent.id))]


# --- happy path ------------------------------------------------------------------


class TestHappyPath:
    def test_planted_bug_is_proven_in_the_real_sandbox_and_auto_merged(
        self, db_session, prodfix_env
    ) -> None:
        repo = _repo(db_session)
        incident = _incident(db_session)
        gh = _github()
        runner = default_runner(timeout=60, memory_mb=1024, require_netns=False)

        status = process_incident(db_session, incident, repo, _deps(gh, runner=runner))

        proof = incident.evidence["proof"]
        assert proof["failed_before"], proof["before_output"]
        assert proof["reproduces_error"]
        assert proof["passed_after"], proof["after_output"]
        assert proof["existing_tests"] == "passed", proof["tests_output"]
        assert status == IncidentStatus.pr_open.value
        assert incident.confidence is not None and incident.confidence >= 0.9
        assert incident.evidence["suspect"]["commit"] == SUSPECT
        assert incident.evidence["suspect"]["pr_number"] == 7
        assert incident.evidence["frames"][0]["path"] == "shop/pricing.py"
        assert prodfix_env == [(str(incident.id), 60)]  # merge check scheduled

        # the PR: a NEW ido/fix/prod-* branch into main, with fix + test
        refs = _ops(gh, "create_ref")
        assert [r["ref"] for r in refs] == [
            f"refs/heads/ido/fix/prod-{incident.external_key.lower()}"
        ]
        tree = _ops(gh, "create_tree")[0]["entries"]
        assert {e["path"] for e in tree} == {"shop/pricing.py", "tests/test_prodfix_pricing.py"}
        pull = _ops(gh, "create_pull")[0]
        assert pull["base"] == "main" and pull["head"].startswith("ido/fix/prod-")
        assert "Confidence 0.9" in pull["body"] and "regression_proven" in pull["body"]

        # CI green -> merge, pinned to Ido's own commit (after the merge the
        # test file exists on main, so the revert branch can delete it)
        gh._file_contents["tests/test_prodfix_pricing.py"] = REGRESSION_TEST  # noqa: SLF001
        status = merge_check(db_session, incident, repo, gh)
        assert status == IncidentStatus.merged.value
        merges = _ops(gh, "merge_pull")
        assert merges == [
            {
                "op": "merge_pull",
                "number": 99,
                "sha": FIX_COMMIT,
                "method": "squash",
                "title": f"Ido prod fix: ZeroDivisionError ({incident.external_key})",
            }
        ]
        # audit + evidence comment + one-click revert branch
        assert "prodfix_auto_merged" in _actions(db_session)
        event = db_session.scalar(
            select(AuditEvent).where(AuditEvent.action == "prodfix_auto_merged")
        )
        assert event.payload["signals"]["regression_proven"] is True
        assert event.payload["head_sha"] == FIX_COMMIT
        revert_ref = _ops(gh, "create_ref")[-1]["ref"]
        assert revert_ref == f"refs/heads/ido/fix/revert-{incident.external_key.lower()}"
        revert_tree = _ops(gh, "create_tree")[-1]["entries"]
        assert {
            "path": "tests/test_prodfix_pricing.py",
            "mode": "100644",
            "type": "blob",
            "sha": None,
        } in revert_tree
        comment = _ops(gh, "post_issue_comment")[-1]["body"]
        assert "auto-merged" in comment
        assert f"compare/main...ido/fix/revert-{incident.external_key.lower()}" in comment

    def test_ido_never_creates_a_ref_outside_the_fix_prefix(self, db_session) -> None:
        repo = _repo(db_session)
        incident = _incident(db_session)
        gh = _github()
        process_incident(db_session, incident, repo, _deps(gh))
        merge_check(db_session, incident, repo, gh)
        for call in _ops(gh, "create_ref"):
            assert call["ref"].startswith("refs/heads/ido/fix/")
        assert not _ops(gh, "delete_ref")


# --- each failed condition blocks the merge -------------------------------------


class TestEachConditionBlocks:
    def _opened(self, db_session, gh=None, **deps_kw):
        repo = _repo(db_session)
        incident = _incident(db_session)
        gh = gh or _github()
        status = process_incident(db_session, incident, repo, _deps(gh, **deps_kw))
        return repo, incident, gh, status

    def test_not_opted_in_opens_pr_but_never_merges(self, db_session, prodfix_env) -> None:
        gh = _github(ido_yml='prodfix:\n  test_command: "python -m pytest -q"\n')
        repo, incident, gh, status = self._opened(db_session, gh)
        assert status == IncidentStatus.needs_human.value
        assert _ops(gh, "create_pull")  # the PR is always opened
        assert prodfix_env == []  # no merge check
        gates = {g["name"]: g["ok"] for g in incident.decision["gates"]}
        assert gates["repo_opted_in"] is False
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")

    def test_confidence_below_threshold_blocks(self, db_session) -> None:
        verdict = {"agrees": False, "reason": "hides the bug"}
        repo, incident, gh, status = self._opened(db_session, verdict=verdict)
        assert incident.confidence is not None and incident.confidence < 0.9
        assert status == IncidentStatus.needs_human.value
        assert "BLOCKS: confidence" in _ops(gh, "create_pull")[0]["body"]

    def test_threshold_is_configurable(self, db_session, monkeypatch) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_AUTO_MERGE_THRESHOLD", "0.999")
        repo, incident, gh, status = self._opened(db_session)
        assert status == IncidentStatus.needs_human.value

    def test_regression_not_reproduced_blocks(self, db_session) -> None:
        # the test passes on the unfixed code: it proves nothing
        repo, incident, gh, status = self._opened(db_session, runner=_scripted_runner(before_rc=0))
        assert incident.evidence["signals"]["regression_proven"] is False
        assert status == IncidentStatus.needs_human.value

    def test_existing_tests_failing_blocks(self, db_session) -> None:
        repo, incident, gh, status = self._opened(db_session, runner=_scripted_runner(tests_rc=1))
        assert incident.evidence["proof"]["existing_tests"] == "failed"
        assert status == IncidentStatus.needs_human.value

    def test_diff_over_the_line_limit_blocks(self, db_session, monkeypatch) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_AUTO_MERGE_MAX_DIFF_LINES", "1")
        repo, incident, gh, status = self._opened(db_session)
        gates = {g["name"]: g["ok"] for g in incident.decision["gates"]}
        assert gates["diff_small"] is False and status == IncidentStatus.needs_human.value

    def test_kill_switch_at_pr_time_blocks(self, db_session, monkeypatch) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_KILL_SWITCH", "true")
        repo, incident, gh, status = self._opened(db_session)
        assert status == IncidentStatus.needs_human.value

    def test_kill_switch_flipped_while_waiting_for_ci_blocks(self, db_session, monkeypatch) -> None:
        repo, incident, gh, status = self._opened(db_session)
        assert status == IncidentStatus.pr_open.value
        _setenv(monkeypatch, "IDO_PRODFIX_KILL_SWITCH", "true")  # read live
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")
        assert "kill switch" in _ops(gh, "post_issue_comment")[-1]["body"]

    def test_opt_out_after_pr_opened_blocks(self, db_session) -> None:
        repo, incident, gh, _ = self._opened(db_session)
        gh._file_contents[".ido.yml"] = "prodfix:\n  auto_merge: false\n"  # noqa: SLF001
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")

    def test_ci_red_blocks(self, db_session) -> None:
        repo, incident, gh, _ = self._opened(db_session)
        gh.check_runs_by_sha[FIX_COMMIT] = [
            {"name": "ci", "status": "completed", "conclusion": "failure"}
        ]
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")
        assert "CI is red" in incident.decision["blocked_reason"]

    def test_ci_pending_waits_then_hands_over(self, db_session, prodfix_env) -> None:
        repo, incident, gh, _ = self._opened(db_session)
        gh.check_runs_by_sha[FIX_COMMIT] = [{"name": "ci", "status": "in_progress"}]
        prodfix_env.clear()
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.pr_open.value
        assert len(prodfix_env) == 1  # rescheduled
        later = incident.pr_opened_at + timedelta(minutes=31)
        assert merge_check(db_session, incident, repo, gh, now=later) == "needs_human"
        assert not _ops(gh, "merge_pull")

    def test_required_check_missing_is_not_green(self, db_session) -> None:
        repo, incident, gh, _ = self._opened(db_session)
        gh.check_runs_by_sha[FIX_COMMIT] = [
            {"name": "lint", "status": "completed", "conclusion": "success"}
        ]  # "ci" is required by .ido.yml and never reported
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.pr_open.value
        assert not _ops(gh, "merge_pull")

    def test_no_ci_at_all_never_merges(self, db_session) -> None:
        gh = _github(ido_yml="prodfix:\n  auto_merge: true\n  test_command: python -m pytest\n")
        repo, incident, gh, _ = self._opened(db_session, gh)
        gh.check_runs_by_sha = {}
        later = incident.pr_opened_at + timedelta(hours=1)
        assert merge_check(db_session, incident, repo, gh, now=later) == "needs_human"
        assert "no CI checks" in incident.decision["blocked_reason"]
        assert not _ops(gh, "merge_pull")

    def test_extra_commit_on_fix_branch_blocks(self, db_session) -> None:
        repo, incident, gh, _ = self._opened(db_session)
        gh._pull = {"state": "open", "merged": False, "head": {"sha": "someone-else"}}  # noqa: SLF001
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")

    def test_github_refusing_the_merge_hands_over(self, db_session) -> None:
        repo, incident, gh, _ = self._opened(db_session)
        gh.merge_error = GitHubError(409, "Head branch was modified")
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert "prodfix_auto_merged" not in _actions(db_session)

    def test_file_changed_since_deploy_blocks(self, db_session) -> None:
        drifted = PRICING.replace("orders", "orders ", 1)
        gh = _github(extra={f"shop/pricing.py@{'d' * 40}": drifted})
        body = {**GENERIC_ERROR, "release": "d" * 40}
        repo = _repo(db_session)
        incident = _incident(db_session, body)
        status = process_incident(db_session, incident, repo, _deps(gh))
        gates = {g["name"]: g["ok"] for g in incident.decision["gates"]}
        assert gates["base_matches_deploy"] is False
        assert status == IncidentStatus.needs_human.value


class TestRiskyPathNeverAutoMerged:
    def test_payment_file_fix_is_never_merged_even_with_full_evidence(
        self, db_session, prodfix_env
    ) -> None:
        repo = _repo(db_session)
        body = {
            **GENERIC_ERROR,
            "frames": [{"file": "shop/billing.py", "line": 3, "function": "average_order_value"}],
        }
        incident = _incident(db_session, body)
        gh = _github()
        fix = {
            **FIX_OUTPUT,
            "file_path": "shop/billing.py",
            "patch": FIX_PATCH.replace("shop/pricing.py", "shop/billing.py"),
            "confidence": 1.0,
        }
        status = process_incident(db_session, incident, repo, _deps(gh, fix=fix))
        assert status == IncidentStatus.needs_human.value
        assert prodfix_env == []
        assert incident.evidence["signals"]["risky_paths"] == ["shop/billing.py"]
        assert "BLOCKS: no_risky_paths" in _ops(gh, "create_pull")[0]["body"]
        # even a forced merge check refuses
        incident.status = IncidentStatus.pr_open.value
        db_session.commit()
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")


# --- no PR when there is nothing safe to propose -----------------------------------


class TestNoPullRequest:
    def test_no_frame_maps_to_the_repo(self, db_session) -> None:
        repo = _repo(db_session)
        body = {**GENERIC_ERROR, "frames": [{"file": "/srv/nowhere.py", "line": 1}]}
        incident = _incident(db_session, body)
        gh = _github()
        assert process_incident(db_session, incident, repo, _deps(gh)) == "failed"
        assert not _ops(gh, "create_pull") and "no stack frame" in (incident.error or "")

    def test_model_finds_no_safe_fix(self, db_session) -> None:
        repo = _repo(db_session)
        incident = _incident(db_session)
        gh = _github()
        empty = {"root_cause": "needs a migration", "patch": ""}
        assert process_incident(db_session, incident, repo, _deps(gh, fix=empty)) == "failed"
        assert not _ops(gh, "create_pull")

    def test_patch_that_does_not_apply_is_refused(self, db_session) -> None:
        repo = _repo(db_session)
        incident = _incident(db_session)
        gh = _github()
        bad = {**FIX_OUTPUT, "patch": FIX_PATCH.replace("total = sum", "total = add")}
        assert process_incident(db_session, incident, repo, _deps(gh, fix=bad)) == "failed"
        assert "validation" in (incident.error or "")
        assert not _ops(gh, "create_ref")

    def test_test_file_that_already_exists_is_never_overwritten(self, db_session) -> None:
        repo = _repo(db_session)
        incident = _incident(db_session)
        gh = _github()
        clash = {**FIX_OUTPUT, "test_path": "tests/test_pricing.py"}
        assert process_incident(db_session, incident, repo, _deps(gh, fix=clash)) == "failed"
        assert "already exists" in (incident.error or "")

    def test_model_error_fails_cleanly(self, db_session) -> None:
        repo = _repo(db_session)
        incident = _incident(db_session)
        gh = _github()
        deps = Deps(gh, FakeLLM([RuntimeError("boom")]), FakeLLM([AGREE]), _scripted_runner())
        assert process_incident(db_session, incident, repo, deps) == "failed"

    def test_verifier_error_counts_as_disagreement(self, db_session) -> None:
        repo = _repo(db_session)
        incident = _incident(db_session)
        gh = _github()
        deps = Deps(gh, FakeLLM([FIX_OUTPUT]), FakeLLM([RuntimeError("x")]), _scripted_runner())
        assert process_incident(db_session, incident, repo, deps) == "needs_human"
        assert incident.evidence["verifier"]["agrees"] is False


# --- HTTP intake ----------------------------------------------------------------------


@pytest.fixture
def client(monkeypatch: pytest.MonkeyPatch):
    enqueued: list[str] = []
    monkeypatch.setattr("ido.queue.enqueue.enqueue_prodfix", lambda i: enqueued.append(i) or "j")
    import ido.db.models  # noqa: F401 - register tables
    from ido.api.app import app
    from ido.api.routers.prodfix import limiter
    from ido.db.base import Base
    from ido.db.session import get_engine

    limiter.reset()
    Base.metadata.create_all(get_engine())
    with TestClient(app) as c:
        yield c, enqueued
    limiter.reset()


def _post(c: TestClient, body: dict | bytes, *, secret: str = SECRET, headers=None, query=""):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    h = {"Content-Type": "application/json", "X-Ido-Signature": sign(secret, raw)}
    h.update(headers or {})
    return c.post(f"/api/webhooks/errors{query}", content=raw, headers=h)


class TestIntakeApi:
    def test_accepts_and_enqueues(self, client) -> None:
        c, enqueued = client
        r = _post(c, GENERIC_ERROR)
        assert r.status_code == 202 and r.json()["status"] == "accepted"
        assert r.json()["incident"].startswith("PF-")
        assert len(enqueued) == 1

    def test_bad_signature_rejected(self, client) -> None:
        c, enqueued = client
        r = _post(c, GENERIC_ERROR, secret="wrong")
        assert r.status_code == 401 and enqueued == []
        assert SECRET not in r.text

    def test_missing_signature_rejected(self, client) -> None:
        c, _ = client
        r = c.post("/api/webhooks/errors", content=json.dumps(GENERIC_ERROR).encode())
        assert r.status_code == 401

    def test_duplicate_error_is_deduped(self, client, db_session) -> None:
        c, enqueued = client
        assert _post(c, GENERIC_ERROR).status_code == 202
        again = {**GENERIC_ERROR, "message": "division by zero (order 991)"}
        again["frames"] = [{**again["frames"][0], "line": 4}, *again["frames"][1:]]
        r = _post(c, again)  # same bug: other line, other message
        assert r.status_code == 200 and r.json()["status"] == "duplicate"
        assert len(enqueued) == 1
        incident = db_session.scalar(select(ProductionIncident))
        assert incident.occurrences == 2

    def test_sentry_webhook_with_sentry_signature(self, client) -> None:
        c, enqueued = client
        sentry = {
            "action": "triggered",
            "data": {
                "event": {
                    "release": f"shop@{DEPLOYED[:12]}",
                    "environment": "production",
                    "exception": {
                        "values": [
                            {
                                "type": "ZeroDivisionError",
                                "value": "division by zero",
                                "stacktrace": {
                                    "frames": [
                                        {
                                            "filename": "app.py",
                                            "lineno": 9,
                                            "function": "report",
                                            "in_app": True,
                                        },
                                        {
                                            "filename": "shop/pricing.py",
                                            "lineno": 3,
                                            "function": "average_order_value",
                                            "in_app": True,
                                        },
                                    ]
                                },
                            }
                        ]
                    },
                }
            },
        }
        raw = json.dumps(sentry).encode()
        hexsig = sign(SECRET, raw).removeprefix("sha256=")
        r = c.post(
            f"/api/webhooks/errors?repo={REPO}",
            content=raw,
            headers={"Sentry-Hook-Signature": hexsig},
        )
        assert r.status_code == 202, r.text
        assert len(enqueued) == 1

    def test_disabled_by_default(self, client, monkeypatch) -> None:
        c, _ = client
        _setenv(monkeypatch, "IDO_PRODFIX_ENABLED", "false")
        assert _post(c, GENERIC_ERROR).status_code == 404

    def test_no_secret_means_no_endpoint(self, client, monkeypatch) -> None:
        c, _ = client
        _setenv(monkeypatch, "IDO_PRODFIX_WEBHOOK_SECRET", "")
        assert _post(c, GENERIC_ERROR, secret="").status_code == 404

    def test_oversized_body_rejected(self, client, monkeypatch) -> None:
        c, _ = client
        _setenv(monkeypatch, "IDO_PRODFIX_MAX_BODY_BYTES", "200")
        big = {**GENERIC_ERROR, "message": "x" * 500}
        assert _post(c, big).status_code == 413

    def test_rate_limited_per_ip(self, client, monkeypatch) -> None:
        c, _ = client
        _setenv(monkeypatch, "IDO_PRODFIX_RATE_LIMIT_PER_MINUTE", "2")
        codes = [_post(c, GENERIC_ERROR).status_code for _ in range(3)]
        assert codes[-1] == 429

    def test_invalid_bodies_are_400(self, client) -> None:
        c, enqueued = client
        assert _post(c, b"not json").status_code == 400
        assert _post(c, {**GENERIC_ERROR, "repository": "nope"}).status_code == 400
        assert _post(c, {**GENERIC_ERROR, "frames": []}).status_code == 400
        assert enqueued == []

    def test_per_repo_daily_cap(self, client, monkeypatch) -> None:
        c, enqueued = client
        _setenv(monkeypatch, "IDO_PRODFIX_MAX_FIXES_PER_REPO_DAY", "1")
        assert _post(c, GENERIC_ERROR).status_code == 202
        other = {**GENERIC_ERROR, "error_type": "KeyError"}
        r = _post(c, other)
        assert r.status_code == 200 and r.json()["status"] == "rate_limited"
        assert len(enqueued) == 1

    def test_queue_down_answers_503_and_keeps_no_row(self, client, monkeypatch, db_session):
        c, _ = client

        def down(_i: str) -> str:
            raise ConnectionError("redis down")

        monkeypatch.setattr("ido.queue.enqueue.enqueue_prodfix", down)
        assert _post(c, GENERIC_ERROR).status_code == 503
        assert db_session.scalar(select(ProductionIncident)) is None

"""Regression tests for the independent security review of PR #39.

One class per finding; each test failed on the reviewed code and passes now.
Fake GitHub + fake LLM; the sandbox tests use the REAL shared jail.
"""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest
from sqlalchemy import select

from ido.db.models import AuditEvent, Installation, Repository
from ido.db.models_prodfix import IncidentStatus, ProdfixWebhookKey, ProductionIncident
from ido.fixes.paths import repo_path_problem, safe_join
from ido.fixes.worker import reverse_apply, validate_patch
from ido.prodfix.keys import (
    WebhookKeyError,
    cipher,
    create_key,
    resolve_key,
    revoke_keys,
    rotate_key,
    sign,
)
from ido.prodfix.killswitch import kill_switch_state, set_kill_switch
from ido.prodfix.policy import auto_merge_path_problem
from ido.prodfix.prove import default_runner, prove_fix
from ido.prodfix.sandbox import RunResult, SandboxConfig, sandbox_problem
from ido.prodfix.worker import merge_check, process_incident
from tests.integration import test_prodfix_flow as flow
from tests.integration.test_prodfix_flow import (
    FIX_COMMIT,
    FIX_OUTPUT,
    FIX_PATCH,
    FIXED_PRICING,
    GENERIC_ERROR,
    MASTER,
    MERGE_SHA,
    PRICING,
    REPO,
    _deps,
    _github,
    _incident,
    _ops,
    _repo,
    _setenv,
)

# the flow module's fixtures, shared (prodfix_env is autouse there and here)
client = flow.client
prodfix_env = flow.prodfix_env

JAIL = SandboxConfig(timeout_s=60, memory_mb=1024)
needs_jail = pytest.mark.skipif(bool(sandbox_problem(JAIL)), reason="Landlock jail unavailable")


def _opened(db_session, gh=None, **kw):
    repo = _repo(db_session)
    incident = _incident(db_session)
    gh = gh or _github()
    status = process_incident(db_session, incident, repo, _deps(gh, **kw))
    return repo, incident, gh, status


def _gates(incident) -> dict[str, bool]:
    return {g["name"]: g["ok"] for g in incident.decision["gates"]}


# --- 1. CRITICAL: per-repository secret, repo derived from the key -----------------------


class TestPerRepositoryKeys:
    def test_key_of_repo_a_cannot_file_an_error_for_repo_b(self, client, db_session) -> None:
        r = client.post({**GENERIC_ERROR, "repository": "victim/other"})
        assert r.status_code == 400 and client.enqueued == []

    def test_query_repo_is_ignored_the_key_decides(self, client, db_session) -> None:
        body = {k: v for k, v in GENERIC_ERROR.items() if k != "repository"}
        raw = json.dumps(body).encode()
        r = client.c.post(
            f"/api/webhooks/errors/{client.key_id}?repo=victim/other",
            content=raw,
            headers=sign(client.secret, raw),
        )
        assert r.status_code == 202, r.text
        db_session.expire_all()
        incident = db_session.scalar(select(ProductionIncident))
        assert incident.repository_full_name == REPO

    def test_secret_of_another_repo_is_refused(self, client, db_session) -> None:
        inst = db_session.scalar(select(Installation))
        db_session.add(
            Repository(
                github_repo_id=11,
                installation_id=inst.id,
                full_name="acme/other",
                default_branch="main",
            )
        )
        db_session.commit()
        _row, other_secret = create_key(
            db_session, "acme/other", master_key=MASTER, actor="t", scheme="ido"
        )
        db_session.commit()
        # acme/other's secret on acme/shop's key id
        assert client.post(GENERIC_ERROR, secret=other_secret).status_code == 401

    def test_secret_is_stored_encrypted(self, db_session) -> None:
        _repo(db_session)
        row, secret = create_key(db_session, REPO, master_key=MASTER, actor="t", scheme="ido")
        assert secret not in row.secret_encrypted
        assert resolve_key(db_session, row.key_id, master_key=MASTER).secret == secret  # type: ignore[union-attr]
        wrong = "another-master-key-0123456789-abcdefgh"
        assert resolve_key(db_session, row.key_id, master_key=wrong) is None

    def test_no_or_short_master_key_refuses(self, db_session) -> None:
        _repo(db_session)
        assert cipher("") is None and cipher("short") is None
        with pytest.raises(WebhookKeyError):
            create_key(db_session, REPO, master_key="short", actor="t", scheme="ido")

    def test_only_installed_repositories_get_a_key(self, db_session) -> None:
        with pytest.raises(WebhookKeyError):
            create_key(db_session, "nobody/nothing", master_key=MASTER, actor="t", scheme="ido")

    def test_one_active_key_per_repo_rotate_and_revoke(self, db_session) -> None:
        _repo(db_session)
        old, _ = create_key(db_session, REPO, master_key=MASTER, actor="t", scheme="ido")
        with pytest.raises(WebhookKeyError):
            create_key(db_session, REPO, master_key=MASTER, actor="t", scheme="ido")
        new, _ = rotate_key(db_session, REPO, master_key=MASTER, actor="t")
        assert resolve_key(db_session, old.key_id, master_key=MASTER) is None
        assert resolve_key(db_session, new.key_id, master_key=MASTER) is not None
        assert revoke_keys(db_session, REPO, actor="t") == [new.key_id]
        assert resolve_key(db_session, new.key_id, master_key=MASTER) is None
        actions = {e.action for e in db_session.scalars(select(AuditEvent))}
        assert {"prodfix_key_created", "prodfix_key_rotated", "prodfix_key_revoked"} <= actions

    def test_rotation_grace_keeps_the_old_key_briefly(self, db_session) -> None:
        _repo(db_session)
        old, _ = create_key(db_session, REPO, master_key=MASTER, actor="t", scheme="ido")
        rotate_key(db_session, REPO, master_key=MASTER, actor="t", grace_minutes=10)
        assert resolve_key(db_session, old.key_id, master_key=MASTER) is not None

    def test_rotated_out_key_is_refused_over_http(self, client, db_session) -> None:
        rotate_key(db_session, REPO, master_key=MASTER, actor="t", scheme="ido")
        db_session.commit()
        assert client.post(GENERIC_ERROR).status_code == 401

    def test_admin_api_rotates(self, client, db_session) -> None:
        r = client.c.post(
            "/api/admin/prodfix/keys/rotate",
            json={"repository": REPO, "scheme": "ido"},
            headers={"Authorization": "Bearer test-admin-token"},
        )
        assert r.status_code == 200, r.text
        new_id, new_secret = r.json()["key_id"], r.json()["secret"]
        assert client.post(GENERIC_ERROR).status_code == 401  # old key gone
        assert client.post(GENERIC_ERROR, key_id=new_id, secret=new_secret).status_code == 202

    def test_cli_rotate(self, client, db_session, monkeypatch, capsys) -> None:
        import sys

        from ido import cli

        monkeypatch.setattr(
            sys, "argv", ["ido", "prodfix", "keys", "rotate", REPO, "--scheme", "ido"]
        )
        cli.main()
        out = capsys.readouterr().out
        db_session.expire_all()
        active = [
            k
            for k in db_session.scalars(select(ProdfixWebhookKey))
            if k.expires_at is None or k.key_id in out
        ]
        assert any(k.key_id in out for k in active)
        assert client.post(GENERIC_ERROR).status_code == 401

    def test_replayed_delivery_is_refused(self, client) -> None:
        raw = json.dumps(GENERIC_ERROR).encode()
        headers = sign(client.secret, raw)
        url = f"/api/webhooks/errors/{client.key_id}"
        assert client.c.post(url, content=raw, headers=headers).status_code == 202
        assert client.c.post(url, content=raw, headers=headers).status_code == 409

    def test_stale_timestamp_is_refused(self, client) -> None:
        import time

        raw = json.dumps(GENERIC_ERROR).encode()
        headers = sign(client.secret, raw, int(time.time()) - 301)
        r = client.c.post(f"/api/webhooks/errors/{client.key_id}", content=raw, headers=headers)
        assert r.status_code == 401


# --- 9. MEDIUM: rate limits only after the signature; per installation ---------------------


class TestRateLimits:
    def test_unsigned_flood_does_not_lock_out_the_real_sender(self, client, monkeypatch) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_RATE_LIMIT_PER_MINUTE", "2")
        for _ in range(5):  # same socket peer (the proxy), no valid signature
            assert client.post(GENERIC_ERROR, secret="forged-secret-0123456789").status_code == 401
        assert client.post(GENERIC_ERROR).status_code == 202

    def test_per_key_limit_counts_signed_requests(self, client, monkeypatch) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_RATE_LIMIT_PER_MINUTE", "2")
        codes = [client.post({**GENERIC_ERROR, "message": f"m{i}"}).status_code for i in range(3)]
        assert codes[-1] == 429

    def test_per_installation_limit_spans_repositories(self, client, db_session, monkeypatch):
        _setenv(monkeypatch, "IDO_PRODFIX_RATE_LIMIT_PER_INSTALLATION_MINUTE", "2")
        inst = db_session.scalar(select(Installation))
        db_session.add(
            Repository(
                github_repo_id=12, installation_id=inst.id, full_name="acme/b", default_branch="m"
            )
        )
        db_session.commit()
        other, other_secret = create_key(
            db_session, "acme/b", master_key=MASTER, actor="t", scheme="ido"
        )
        db_session.commit()
        body = {k: v for k, v in GENERIC_ERROR.items() if k != "repository"}
        assert client.post(body).status_code == 202
        assert client.post(body, key_id=other.key_id, secret=other_secret).status_code == 202
        r = client.post({**body, "message": "x"}, key_id=other.key_id, secret=other_secret)
        assert r.status_code == 429

    def test_pre_auth_ip_limit_only_with_a_trusted_header(self, client, monkeypatch) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_IP_RATE_LIMIT_PER_MINUTE", "1")
        bad = "forged-secret-0123456789"
        # no trusted header configured: the per-IP limit does not apply at all
        assert client.post(GENERIC_ERROR, secret=bad).status_code == 401
        assert client.post(GENERIC_ERROR, secret=bad).status_code == 401
        _setenv(monkeypatch, "IDO_PRODFIX_TRUSTED_IP_HEADER", "x-real-ip")
        attacker = {"X-Real-IP": "203.0.113.9"}
        assert client.post(GENERIC_ERROR, secret=bad, headers=attacker).status_code == 401
        assert client.post(GENERIC_ERROR, secret=bad, headers=attacker).status_code == 429
        # the real sender has another address: unaffected
        assert client.post(GENERIC_ERROR, headers={"X-Real-IP": "198.51.100.7"}).status_code == 202


# --- 3. HIGH: every run on a fresh tree (no fake fail-then-pass) --------------------------


def _tarball(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"top/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


# fails the first time it runs (and leaves a marker), passes when the marker exists
MARKER_TEST = """\
import os, pathlib

def test_flaky_by_design():
    here = pathlib.Path(__file__).parent
    candidates = [here / "marker", pathlib.Path(os.environ.get("HOME", "/nonexistent")) / "marker"]
    if any(p.exists() for p in candidates):
        return
    for p in candidates:
        try:
            p.write_text("seen")
        except OSError:
            pass
    raise ZeroDivisionError("first run")
"""


class TestFreshTreePerRun:
    def test_runs_never_share_a_tree(self) -> None:
        roots: list[Path] = []

        def runner(argv: list[str], cwd: Path) -> RunResult:
            roots.append(cwd)
            (cwd.parent / "scratch-x").mkdir()  # what a run may write: its own scratch
            (cwd.parent / "scratch-x" / "marker").write_text("x")
            assert not any((r.parent / "scratch-x" / "seen").exists() for r in roots[:-1])
            return RunResult(1 if len(roots) == 1 else 0, "ZeroDivisionError", False, "jail")

        prove_fix(
            _tarball({"m.py": "x = 1\n"}),
            fix_path="m.py",
            fixed_content="x = 2\n",
            test_path="tests/test_m.py",
            test_code="def test_x():\n    assert 1\n",
            error_type="ZeroDivisionError",
            test_command=["python", "-m", "pytest"],
            runner=runner,
        )
        assert len(roots) == 3 and len({r.parent for r in roots}) == 3

    def test_tree_is_read_only(self) -> None:
        seen: list[bool] = []

        def runner(argv: list[str], cwd: Path) -> RunResult:
            import os

            seen.append(os.access(cwd / "m.py", os.W_OK) or os.access(cwd, os.W_OK))
            return RunResult(0, "", False, "jail")

        prove_fix(
            _tarball({"m.py": "x = 1\n"}),
            fix_path="m.py",
            fixed_content="x = 2\n",
            test_path="tests/test_m.py",
            test_code="def test_x():\n    assert 1\n",
            error_type="E",
            test_command=[],
            runner=runner,
        )
        assert seen == [False, False]

    @needs_jail
    def test_marker_trick_is_not_proven_in_the_real_jail(self) -> None:
        proof = prove_fix(
            _tarball({"m.py": "x = 1\n"}),
            fix_path="m.py",
            fixed_content="x = 1  # a no-op 'fix'\n",
            test_path="tests/test_m.py",
            test_code=MARKER_TEST,
            error_type="ZeroDivisionError",
            test_command=[],
            runner=default_runner(JAIL),
        )
        assert proof.ran and proof.failed_before
        # the test raises ZeroDivisionError itself: not a reproduction (fix 7)
        assert not proof.reproduces_error
        assert not proof.passed_after, proof.after_output
        assert not proof.regression_proven


# --- 4. HIGH: hard gates for stack frames and source-file types ---------------------------


class TestHardPathGates:
    @pytest.mark.parametrize(
        "path",
        [
            "Makefile",
            "Dockerfile",
            "deploy.sh",
            "scripts/release.py",
            "bin/run.js",
            ".husky/pre-commit",
            ".github/workflows/ci.yml",
            ".eslintrc.js",
            "package.json",
            "package-lock.json",
            "poetry.lock",
            "go.mod",
            "Cargo.toml",
            "setup.py",
            "conftest.py",
            "tests/conftest.py",
            "webpack.config.js",
            "vite.config.ts",
            "jest.config.cjs",
            "build.rs",
            "noxfile.py",
            "sitecustomize.py",
            "README.md",
            "src/app.pth",
        ],
    )
    def test_never_auto_merged(self, path) -> None:
        assert auto_merge_path_problem(path), path

    @pytest.mark.parametrize(
        "path",
        [
            "shop/pricing.py",
            "src/cart.ts",
            "web/App.tsx",
            "lib/x.rb",
            "cmd/server/main.go",
            "src/A.java",
            "src/lib.rs",
            "app/x.php",
            "tests/test_prodfix_pricing.py",
            "src/cart.test.mjs",
        ],
    )
    def test_application_source_is_allowed(self, path) -> None:
        assert auto_merge_path_problem(path) is None

    def test_fix_outside_the_stack_frames_blocks_even_at_full_confidence(
        self, db_session, prodfix_env
    ) -> None:
        extra = {"shop/orders.py": PRICING}
        gh = _github(extra=extra)
        fix = {
            **FIX_OUTPUT,
            "file_path": "shop/orders.py",
            "patch": FIX_PATCH.replace("shop/pricing.py", "shop/orders.py"),
        }
        repo, incident, gh, status = _opened(db_session, gh, fix=fix)
        assert _gates(incident)["fix_in_stack_frames"] is False
        assert status == IncidentStatus.needs_human.value and prodfix_env == []

    def test_test_file_in_a_tooling_dir_blocks(self, db_session, prodfix_env) -> None:
        fix = {**FIX_OUTPUT, "test_path": "scripts/tests/test_prodfix_pricing.py"}
        repo, incident, gh, status = _opened(db_session, fix=fix)
        assert _gates(incident)["source_files_only"] is False
        assert status == IncidentStatus.needs_human.value


# --- 5. HIGH: diff_small counts the test file --------------------------------------------


class TestDiffCountsTheTest:
    def test_big_test_with_tiny_fix_is_over_the_limit(self, db_session, monkeypatch) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_AUTO_MERGE_MAX_DIFF_LINES", "30")
        big_test = FIX_OUTPUT["test_code"] + "".join(
            f"\n\ndef test_extra_{i}():\n    assert True\n" for i in range(10)
        )
        repo, incident, gh, status = _opened(db_session, fix={**FIX_OUTPUT, "test_code": big_test})
        assert incident.evidence["signals"]["changed_lines"] > 30  # 2 fix lines + the test
        assert _gates(incident)["diff_small"] is False
        assert status == IncidentStatus.needs_human.value


# --- 6. HIGH: the kill switch is live (database), no restart ------------------------------


class TestLiveKillSwitch:
    def test_db_switch_stops_a_merge_waiting_for_ci_without_reloading_settings(
        self, db_session
    ) -> None:
        repo, incident, gh, status = _opened(db_session)
        assert status == IncidentStatus.pr_open.value
        set_kill_switch(db_session, engaged=True, actor="ops", reason="incident 42")
        db_session.commit()
        # no get_settings.cache_clear(): the flag is read from the database
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")
        assert "incident 42" in _ops(gh, "post_issue_comment")[-1]["body"]

    def test_repository_scope(self, db_session) -> None:
        repo, incident, gh, status = _opened(db_session)
        set_kill_switch(db_session, engaged=True, actor="ops", repository="other/repo")
        db_session.commit()
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.merged.value
        set_kill_switch(db_session, engaged=True, actor="ops", repository=REPO)
        db_session.commit()
        from ido.core.config import get_settings

        assert kill_switch_state(db_session, get_settings(), REPO).engaged
        assert not kill_switch_state(db_session, get_settings(), "acme/elsewhere").engaged

    def test_switch_off_again_allows(self, db_session) -> None:
        from ido.core.config import get_settings

        set_kill_switch(db_session, engaged=True, actor="ops")
        assert kill_switch_state(db_session, get_settings(), REPO).engaged
        set_kill_switch(db_session, engaged=False, actor="ops")
        assert not kill_switch_state(db_session, get_settings(), REPO).engaged

    def test_unreadable_switch_counts_as_engaged(self, db_session, monkeypatch) -> None:
        from ido.core.config import get_settings

        def broken(*a, **k):
            raise RuntimeError("db down")

        monkeypatch.setattr(db_session, "scalars", broken)
        assert kill_switch_state(db_session, get_settings(), REPO).engaged

    def test_env_var_stays_a_hard_off(self, db_session, monkeypatch) -> None:
        from ido.core.config import get_settings

        _setenv(monkeypatch, "IDO_PRODFIX_KILL_SWITCH", "true")
        set_kill_switch(db_session, engaged=False, actor="ops")
        assert kill_switch_state(db_session, get_settings(), REPO).engaged

    def test_admin_api_and_cli(self, client, db_session, monkeypatch, capsys) -> None:
        import sys

        from ido import cli
        from ido.core.config import get_settings

        auth = {"Authorization": "Bearer test-admin-token"}
        r = client.c.post("/api/admin/prodfix/kill-switch", json={"engaged": True}, headers=auth)
        assert r.status_code == 200 and r.json()["engaged"] is True
        db_session.expire_all()
        assert kill_switch_state(db_session, get_settings(), REPO).engaged
        monkeypatch.setattr(sys, "argv", ["ido", "prodfix", "kill-switch", "off"])
        cli.main()
        assert "off" in capsys.readouterr().out
        db_session.expire_all()
        assert not kill_switch_state(db_session, get_settings(), REPO).engaged


# --- 7. MEDIUM: named checks, strict conclusions, re-check right before merge -------------


class TestMergeChecks:
    def test_skipped_required_check_never_merges(self, db_session) -> None:
        repo, incident, gh, _ = _opened(db_session)
        gh.check_runs_by_sha[FIX_COMMIT] = [
            {"name": "ci", "status": "completed", "conclusion": "skipped", "app": flow.GHA}
        ]
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")

    def test_head_moving_between_check_and_merge_is_caught(self, db_session) -> None:
        repo, incident, gh, _ = _opened(db_session)
        heads = iter([FIX_COMMIT, "someone-pushed"])
        real_get_pull = gh.get_pull

        def moving(repo_name, number):
            pull = dict(real_get_pull(repo_name, number))
            pull["head"] = {"sha": next(heads, "someone-pushed")}
            return pull

        gh.get_pull = moving  # type: ignore[method-assign]
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")

    def test_kill_switch_flipped_during_the_check_is_caught(self, db_session) -> None:
        repo, incident, gh, _ = _opened(db_session)
        real_runs = gh.check_runs

        def runs_then_flip(repo_name, sha):
            set_kill_switch(db_session, engaged=True, actor="ops")
            db_session.commit()
            return real_runs(repo_name, sha)

        gh.check_runs = runs_then_flip  # type: ignore[method-assign]
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")

    def test_merge_is_pinned_to_the_proven_sha(self, db_session) -> None:
        repo, incident, gh, _ = _opened(db_session)
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.merged.value
        assert _ops(gh, "merge_pull")[0]["sha"] == FIX_COMMIT


# --- 8. MEDIUM: model-chosen paths are validated -------------------------------------------


class TestModelPaths:
    @pytest.mark.parametrize(
        "path",
        ["../../etc/passwd", "/etc/passwd", "shop/../../x.py", "shop//x.py", ".git/config", ""],
    )
    def test_repo_path_problem(self, path) -> None:
        assert repo_path_problem(path)

    @pytest.mark.parametrize("path", ["../../etc/passwd", "/etc/passwd", "a/../../b.py"])
    def test_fix_path_from_the_model_is_refused(self, db_session, path) -> None:
        fix = {**FIX_OUTPUT, "file_path": path}
        repo, incident, gh, status = _opened(db_session, fix=fix)
        assert status == IncidentStatus.failed.value
        assert "refused fix path" in (incident.error or "")
        assert not _ops(gh, "create_ref") and not _ops(gh, "download_tarball")

    def test_validate_patch_refuses_a_traversal_path(self, tmp_path) -> None:
        patch = "--- a/../../x.py\n+++ b/../../x.py\n@@ -1 +1 @@\n-a\n+b\n"
        checks = validate_patch(patch, expected_path="../../x.py", original="a\n", max_lines=50)
        assert checks[-1]["check"] == "path_safety" and checks[-1]["result"] == "fail"
        assert not (tmp_path.parent / "x.py").exists()

    def test_safe_join_refuses_symlinks(self, tmp_path) -> None:
        (tmp_path / "real").mkdir()
        (tmp_path / "link").symlink_to(tmp_path / "real")
        with pytest.raises(ValueError):
            safe_join(tmp_path, "link/x.py")
        outside = tmp_path.parent / "outside-target"
        (tmp_path / "esc").symlink_to(outside)
        with pytest.raises(ValueError):
            safe_join(tmp_path, "esc")
        assert safe_join(tmp_path, "real/x.py") == tmp_path.resolve() / "real/x.py"

    def test_prove_refuses_a_bad_test_path(self) -> None:
        calls: list[list[str]] = []
        proof = prove_fix(
            _tarball({"m.py": "x = 1\n"}),
            fix_path="m.py",
            fixed_content="x\n",
            test_path="../escape_test.py",
            test_code="def test_x():\n    assert 1\n",
            error_type="E",
            test_command=[],
            runner=lambda argv, cwd: calls.append(argv) or RunResult(0, "", False, "jail"),
        )
        assert not proof.ran and "refused path" in proof.note and calls == []


# --- 10. LOW: revert = reverse-apply the merged patch ---------------------------------------


class TestRevert:
    def test_reverse_apply_keeps_later_edits(self) -> None:
        later = FIXED_PRICING + "\n\ndef added_by_someone_else():\n    return 1\n"
        reverted = reverse_apply(FIX_PATCH, "shop/pricing.py", later)
        assert reverted is not None
        assert "if not orders" not in reverted and "added_by_someone_else" in reverted

    def test_reverse_apply_refuses_when_the_fix_lines_changed(self) -> None:
        edited = FIXED_PRICING.replace("return 0.0", "return None")
        assert reverse_apply(FIX_PATCH, "shop/pricing.py", edited) is None

    def test_revert_branch_never_rewrites_to_base_content(self, db_session) -> None:
        repo, incident, gh, _ = _opened(db_session)
        later = FIXED_PRICING + "\n\ndef added_by_someone_else():\n    return 1\n"
        gh._file_contents[f"shop/pricing.py@{MERGE_SHA}"] = later  # noqa: SLF001
        gh._file_contents[f"tests/test_prodfix_pricing.py@{MERGE_SHA}"] = FIX_OUTPUT[  # noqa: SLF001
            "test_code"
        ]
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.merged.value
        blob = _ops(gh, "create_blob")[-1]["content"]
        assert "added_by_someone_else" in blob and "if not orders" not in blob
        assert incident.revert_branch.startswith("ido/fix/revert-")

    def test_unrevertible_fix_gets_no_branch_but_a_note(self, db_session) -> None:
        repo, incident, gh, _ = _opened(db_session)
        gh._file_contents[f"shop/pricing.py@{MERGE_SHA}"] = "rewritten entirely\n"  # noqa: SLF001
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.merged.value
        assert incident.revert_branch == ""
        assert "by hand" in _ops(gh, "post_issue_comment")[-1]["body"]

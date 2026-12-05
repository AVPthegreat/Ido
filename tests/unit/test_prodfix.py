"""Unit tests for ido.prodfix: parsing, signatures, score, gates, config, sandbox."""

from __future__ import annotations

import io
import sys
import tarfile
from pathlib import Path

import pytest

from ido.core.errors import IdoError
from ido.fixes.push import push_files_branch
from ido.github.fake import FakeGitHubClient
from ido.prodfix import sandbox
from ido.prodfix.confidence import WEIGHTS, Signals, score, small_fix_value
from ido.prodfix.config import parse_prodfix_config
from ido.prodfix.events import EventError, extract_sha, parse_event, parse_traceback
from ido.prodfix.intake import sign, verify
from ido.prodfix.locate import candidate_paths, find_suspect, map_frames
from ido.prodfix.policy import StaticFacts, ci_state, static_gates
from ido.prodfix.prove import prove_fix, regression_command
from ido.prodfix.worker import changed_lines, check_test_path

# --- events ---------------------------------------------------------------------

PY_TB = """Traceback (most recent call last):
  File "/srv/app/app.py", line 9, in report
    return average_order_value(orders)
  File "/srv/app/shop/pricing.py", line 3, in average_order_value
    return total / len(orders)
ZeroDivisionError: division by zero
"""


class TestEvents:
    def test_python_traceback_is_crash_site_first(self) -> None:
        frames = parse_traceback(PY_TB)
        assert [(f.file, f.line, f.function) for f in frames] == [
            ("/srv/app/shop/pricing.py", 3, "average_order_value"),
            ("/srv/app/app.py", 9, "report"),
        ]

    def test_javascript_stack(self) -> None:
        stack = (
            "TypeError: x is undefined\n"
            "    at total (/app/src/cart.js:12:5)\n"
            "    at /app/node_modules/express/index.js:1:1\n"
        )
        frames = parse_traceback(stack)
        assert (frames[0].file, frames[0].line, frames[0].function) == (
            "/app/src/cart.js",
            12,
            "total",
        )
        assert frames[1].in_app is False  # node_modules

    def test_generic_with_stacktrace_string(self) -> None:
        err = parse_event(
            {
                "repository": "a/b",
                "error_type": "ZeroDivisionError",
                "stacktrace": PY_TB,
                "release": "web@3f2a1bc",
            }
        )
        assert err.release_sha == "3f2a1bc"
        assert err.app_frames[0].file.endswith("pricing.py")

    def test_sentry_frames_reversed_and_library_frames_not_in_app(self) -> None:
        body = {
            "data": {
                "event": {
                    "tags": [["sentry:release", "a" * 40]],
                    "exception": {
                        "values": [
                            {"type": "Inner", "value": "x"},
                            {
                                "type": "ValueError",
                                "value": "bad",
                                "stacktrace": {
                                    "frames": [
                                        {"filename": "site-packages/flask/app.py", "lineno": 5},
                                        {
                                            "filename": "web/views.py",
                                            "lineno": 7,
                                            "function": "view",
                                            "in_app": True,
                                        },
                                    ]
                                },
                            },
                        ]
                    },
                }
            }
        }
        err = parse_event(body, repo_hint="o/r")
        assert err.source == "sentry" and err.error_type == "ValueError"
        assert err.release_sha == "a" * 40
        assert err.frames[0].file == "web/views.py" and err.frames[0].in_app
        assert err.frames[1].in_app is False

    def test_fingerprint_ignores_line_and_message(self) -> None:
        base = {
            "repository": "a/b",
            "error_type": "E",
            "message": "id 1",
            "frames": [{"file": "x.py", "line": 3, "function": "f"}],
        }
        moved = {
            **base,
            "message": "id 2",
            "frames": [{"file": "x.py", "line": 9, "function": "f"}],
        }
        other = {**base, "error_type": "KeyError"}
        assert parse_event(base).fingerprint() == parse_event(moved).fingerprint()
        assert parse_event(base).fingerprint() != parse_event(other).fingerprint()

    @pytest.mark.parametrize(
        "body",
        [
            [],
            {"error_type": "E", "frames": [{"file": "x.py", "line": 1}]},  # no repo
            {"repository": "../../etc", "frames": [{"file": "x.py", "line": 1}]},
            {"repository": "a/b", "frames": [{"file": "x.py", "line": 0}]},
            {"repository": "a/b", "frames": [{"file": "site-packages/x.py", "line": 1}]},
            {"repository": "a/b", "data": {"event": {"exception": {}}}},
        ],
    )
    def test_unusable_bodies_raise(self, body) -> None:
        with pytest.raises(EventError):
            parse_event(body)

    def test_extract_sha(self) -> None:
        assert extract_sha("") == ""
        assert extract_sha("v1.2.3") == ""
        assert extract_sha("shop@ABCDEF1") == "abcdef1"


# --- signatures -------------------------------------------------------------------


class TestSignature:
    def test_ido_and_sentry_headers(self) -> None:
        body = b'{"a":1}'
        sig = sign("s3cret", body)
        assert verify("s3cret", body, sig, None)
        assert verify("s3cret", body, None, sig.removeprefix("sha256="))
        assert not verify("s3cret", body + b" ", sig, None)
        assert not verify("other", body, sig, None)
        assert not verify("s3cret", body, None, None)
        assert not verify("", body, sign("", body), None)  # no secret: always refuse


# --- confidence ---------------------------------------------------------------------


def _signals(**kw) -> Signals:
    base = dict(
        regression_proven=True,
        existing_tests_passed=True,
        verifier_agrees=True,
        changed_lines=4,
        frames_only=True,
        risky_paths=(),
        model_confidence=1.0,
    )
    base.update(kw)
    return Signals(**base)  # type: ignore[arg-type]


class TestConfidence:
    def test_weights_sum_to_one(self) -> None:
        assert abs(sum(WEIGHTS.values()) - 1.0) < 1e-9

    def test_everything_proven_scores_one(self) -> None:
        assert score(_signals()) == 1.0

    def test_no_proof_caps_at_060(self) -> None:
        assert score(_signals(regression_proven=False)) == pytest.approx(0.60)

    def test_no_repo_tests_or_no_verifier_stays_below_090(self) -> None:
        assert score(_signals(existing_tests_passed=False)) < 0.90
        assert score(_signals(verifier_agrees=False)) < 0.90

    def test_model_self_rating_alone_is_worth_little(self) -> None:
        nothing = _signals(
            regression_proven=False,
            existing_tests_passed=False,
            verifier_agrees=False,
            frames_only=False,
            changed_lines=100,
            risky_paths=("x",),
            model_confidence=1.0,
        )
        assert score(nothing) == pytest.approx(0.05)

    def test_small_fix_curve(self) -> None:
        assert small_fix_value(10) == 1.0
        assert small_fix_value(35) == pytest.approx(0.5)
        assert small_fix_value(60) == 0.0


# --- policy ---------------------------------------------------------------------------


def _facts(**kw) -> StaticFacts:
    base = dict(
        kill_switch=False,
        opted_in=True,
        confidence=0.95,
        threshold=0.9,
        risky_paths=(),
        changed_lines=3,
        max_diff_lines=30,
        base_matches_deploy=True,
    )
    base.update(kw)
    return StaticFacts(**base)  # type: ignore[arg-type]


class TestPolicy:
    def test_all_gates_pass(self) -> None:
        assert all(g.ok for g in static_gates(_facts()))

    @pytest.mark.parametrize(
        ("change", "gate"),
        [
            ({"kill_switch": True}, "kill_switch_off"),
            ({"opted_in": False}, "repo_opted_in"),
            ({"confidence": 0.89}, "confidence"),
            ({"risky_paths": ("db/migrations/1.py",)}, "no_risky_paths"),
            ({"changed_lines": 31}, "diff_small"),
            ({"base_matches_deploy": False}, "base_matches_deploy"),
        ],
    )
    def test_each_gate_blocks_alone(self, change, gate) -> None:
        failed = [g.name for g in static_gates(_facts(**change)) if not g.ok]
        assert failed == [gate]

    def test_ci_state(self) -> None:
        ok = {"name": "ci", "status": "completed", "conclusion": "success"}
        bad = {"name": "ci", "status": "completed", "conclusion": "failure"}
        running = {"name": "ci", "status": "in_progress"}
        assert ci_state([ok], [], ["ci"]).state == "green"
        assert ci_state([ok, bad], [], ["ci"]).state == "red"  # a failed re-run counts
        assert ci_state([running], [], []).state == "pending"
        assert ci_state([], [], []).state == "none"
        assert ci_state([ok], [], ["ci", "deploy-preview"]).state == "pending"
        assert ci_state([], [{"context": "legacy", "state": "error"}], []).state == "red"
        assert (
            ci_state([], [{"context": "legacy", "state": "success"}], ["legacy"]).state == "green"
        )


# --- config -------------------------------------------------------------------------


class TestConfig:
    def test_defaults_off(self) -> None:
        assert parse_prodfix_config(None).auto_merge is False
        assert parse_prodfix_config("enabled: true\n").auto_merge is False

    def test_parse(self) -> None:
        cfg = parse_prodfix_config(
            "prodfix:\n  auto_merge: true\n  test_command: 'pytest -q tests'\n"
            "  required_checks: [ci]\n  risky_paths: ['src/ledger/*']\n"
        )
        assert cfg.auto_merge and cfg.test_command == ["pytest", "-q", "tests"]
        assert cfg.required_checks == ["ci"]
        assert cfg.risky("src/ledger/post.py") == "src/ledger/*"

    def test_invalid_values_stay_off(self) -> None:
        cfg = parse_prodfix_config("prodfix:\n  auto_merge: 'yes'\n  test_command: 3\n")
        assert cfg.auto_merge is False and cfg.test_command == [] and len(cfg.issues) == 2
        assert parse_prodfix_config("prodfix: [1]\n").issues
        assert parse_prodfix_config(":\n  - bad: [").issues

    @pytest.mark.parametrize(
        "path",
        [
            "alembic/versions/0007.py",
            "app/migrations/0003_drop.py",
            "src/auth/login.py",
            "shop/payments/charge.py",
            "billing/invoice.py",
            "config/settings.py",
            ".github/workflows/ci.yml",
            "requirements.txt",
            "conftest.py",
            "Dockerfile",
        ],
    )
    def test_risky_paths(self, path) -> None:
        assert parse_prodfix_config(None).risky(path)

    def test_ordinary_paths_are_not_risky(self) -> None:
        cfg = parse_prodfix_config(None)
        assert cfg.risky("shop/pricing.py") is None
        assert cfg.risky("tests/test_prodfix_pricing.py") is None


# --- locate ---------------------------------------------------------------------------


class TestLocate:
    def test_candidate_paths(self) -> None:
        assert candidate_paths("/srv/app/shop/p.py") == [
            "srv/app/shop/p.py",
            "app/shop/p.py",
            "shop/p.py",
            "p.py",
        ]
        assert candidate_paths("webpack:///./src/a.js")[0] == "src/a.js"
        assert candidate_paths("../etc/passwd") == []

    def test_map_frames_and_suspect(self) -> None:
        from ido.prodfix.events import Frame

        gh = FakeGitHubClient(file_contents={"shop/p.py": "a\nb\nc\n"})
        frames = [
            Frame("/srv/app/shop/p.py", 3, "f"),
            Frame("/srv/app/gone.py", 1, "g"),
            Frame("/srv/app/shop/p.py", 99, "beyond the file"),
        ]
        mapped = map_frames(gh, "o/r", "sha", frames)
        assert [(m.path, m.line) for m in mapped] == [("shop/p.py", 3)]

        gh.commits_by_path = {"shop/p.py": [{"sha": "c1"}]}
        gh.pulls_by_commit = {"c1": [{"number": 4, "title": "t", "merged_at": None}]}
        suspect = find_suspect(gh, "o/r", "sha", mapped[0])
        assert (suspect.commit, suspect.how, suspect.pr_number) == ("c1", "path_history", 4)
        gh.blame = {"shop/p.py:3": "c0"}
        assert find_suspect(gh, "o/r", "sha", mapped[0]).how == "blame"


# --- worker helpers --------------------------------------------------------------------


class TestWorkerHelpers:
    def test_changed_lines(self) -> None:
        patch = "--- a/x\n+++ b/x\n@@ -1,2 +1,2 @@\n-a\n+b\n c\n"
        assert changed_lines(patch) == 2

    @pytest.mark.parametrize(
        ("path", "ok"),
        [
            ("tests/test_prodfix_x.py", True),
            ("test/x.test.js", True),
            ("../tests/test_x.py", False),
            ("/tmp/test_x.py", False),
            ("tests/helper.py", False),
            ("tests/conftest.py", False),
            ("tests/test_x.sh", False),
        ],
    )
    def test_test_path_problem(self, path, ok) -> None:
        assert (check_test_path(path, parse_prodfix_config(None)) is None) is ok

    def test_regression_command(self) -> None:
        assert regression_command("tests/test_a.py")[:3] == ["python", "-m", "pytest"]  # type: ignore[index]
        assert regression_command("t/a.test.js") == ["node", "--test", "t/a.test.js"]
        assert regression_command("t/a.rb") is None


# --- push ------------------------------------------------------------------------------


class TestPushFilesBranch:
    def test_refuses_branch_outside_prefix(self) -> None:
        gh = FakeGitHubClient(file_contents={"a.py": "x"})
        with pytest.raises(IdoError):
            push_files_branch(
                gh,
                repo_full_name="o/r",
                base_sha="s" * 40,
                branch="main",
                files={"a.py": "y"},
                message="m",
                prefix="ido/fix/",
            )
        assert not [c for c in gh.calls if c["op"] == "create_ref"]

    def test_new_file_and_deletion(self) -> None:
        gh = FakeGitHubClient(
            file_contents={"a.py": "x", "bin/run": "#!"}, file_modes={"bin/run": "100755"}
        )
        push_files_branch(
            gh,
            repo_full_name="o/r",
            base_sha="s" * 40,
            branch="ido/fix/x",
            files={"tests/test_new.py": "t", "bin/run": "#!!", "a.py": None},
            message="m",
            prefix="ido/fix/",
        )
        tree = next(c for c in gh.calls if c["op"] == "create_tree")["entries"]
        by_path = {e["path"]: e for e in tree}
        assert by_path["tests/test_new.py"]["mode"] == "100644"
        assert by_path["bin/run"]["mode"] == "100755"  # mode kept
        assert by_path["a.py"]["sha"] is None

    def test_existing_ref_is_never_updated(self) -> None:
        from ido.github.client import GitHubError

        gh = FakeGitHubClient(file_contents={"a.py": "x"})
        kw = dict(
            repo_full_name="o/r",
            base_sha="s" * 40,
            branch="ido/fix/x",
            files={"a.py": "y"},
            message="m",
            prefix="ido/fix/",
        )
        push_files_branch(gh, **kw)  # type: ignore[arg-type]
        with pytest.raises(GitHubError):
            push_files_branch(gh, **kw)  # type: ignore[arg-type]


# --- sandbox ---------------------------------------------------------------------------


def _tar(entries: list[tarfile.TarInfo], data: dict[str, bytes] | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for info in entries:
            payload = (data or {}).get(info.name, b"")
            info.size = len(payload) if info.isfile() else 0
            tar.addfile(info, io.BytesIO(payload) if info.isfile() else None)
    return buf.getvalue()


class TestSandbox:
    def test_safe_extract_strips_top_dir_and_skips_links(self, tmp_path: Path) -> None:
        f = tarfile.TarInfo("top/pkg/a.py")
        link = tarfile.TarInfo("top/evil")
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        sandbox.safe_extract(_tar([f, link], {"top/pkg/a.py": b"x = 1\n"}), tmp_path)
        assert (tmp_path / "pkg/a.py").read_text() == "x = 1\n"
        assert not (tmp_path / "evil").exists()

    def test_safe_extract_rejects_traversal(self, tmp_path: Path) -> None:
        bad = tarfile.TarInfo("top/../../escape.py")
        with pytest.raises(ValueError):
            sandbox.safe_extract(_tar([bad], {"top/../../escape.py": b"x"}), tmp_path)

    def test_env_is_scrubbed(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("IDO_LLM_API_KEY", "sk-should-never-leak")
        r = sandbox.run_sandboxed(
            [sys.executable, "-c", "import os; print(sorted(os.environ))"],
            tmp_path,
            timeout=30,
            memory_mb=1024,
            require_netns=False,
        )
        assert r.passed
        assert "IDO_LLM_API_KEY" not in r.output and "sk-should" not in r.output

    def test_network_is_blocked(self, tmp_path: Path) -> None:
        code = (
            "import socket\n"
            "try:\n"
            "    socket.create_connection(('1.1.1.1', 53), timeout=2)\n"
            "    print('CONNECTED')\n"
            "except OSError as e:\n"
            "    print('BLOCKED', e)\n"
        )
        r = sandbox.run_sandboxed(
            ["python", "-c", code], tmp_path, timeout=30, memory_mb=1024, require_netns=False
        )
        assert "BLOCKED" in r.output and "CONNECTED" not in r.output

    def test_timeout_kills(self, tmp_path: Path) -> None:
        r = sandbox.run_sandboxed(
            ["python", "-c", "while True: pass"],
            tmp_path,
            timeout=2,
            memory_mb=1024,
            require_netns=False,
        )
        assert r.timed_out and not r.passed

    def test_require_netns_fails_closed(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(sandbox, "netns_available", lambda: False)
        with pytest.raises(sandbox.SandboxUnavailable):
            sandbox.run_sandboxed(
                ["python", "-c", "0"], tmp_path, timeout=5, memory_mb=256, require_netns=True
            )

    def test_proof_without_netns_is_not_proven(self, monkeypatch) -> None:
        monkeypatch.setattr(sandbox, "netns_available", lambda: False)
        from ido.prodfix.prove import default_runner

        f = tarfile.TarInfo("top/m.py")
        proof = prove_fix(
            _tar([f], {"top/m.py": b"x = 1\n"}),
            fix_path="m.py",
            fixed_content="x = 2\n",
            test_path="tests/test_m.py",
            test_code="def test_x():\n    assert 1\n",
            error_type="E",
            test_command=[],
            runner=default_runner(timeout=5, memory_mb=256, require_netns=True),
        )
        assert not proof.regression_proven and "network namespace" in proof.note

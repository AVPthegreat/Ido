"""Unit tests for ido.prodfix: parsing, signatures, score, gates, config, sandbox."""

from __future__ import annotations

import io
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
from ido.prodfix.keys import sign, sign_sentry, verify_signature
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
            },
            repository="a/b",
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
        err = parse_event(body, repository="o/r")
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

        def fp(body: dict) -> str:
            return parse_event(body, repository="a/b").fingerprint()

        assert fp(base) == fp(moved)
        assert fp(base) != fp(other)

    @pytest.mark.parametrize(
        "body",
        [
            [],
            # the body names another repository than the key's
            {"repository": "c/d", "frames": [{"file": "x.py", "line": 1}]},
            {"repository": {"full_name": "c/d"}, "frames": [{"file": "x.py", "line": 1}]},
            {"repository": "../../etc", "frames": [{"file": "x.py", "line": 1}]},
            {"repository": "a/b", "frames": [{"file": "x.py", "line": 0}]},
            {"repository": "a/b", "frames": [{"file": "site-packages/x.py", "line": 1}]},
            {"repository": "a/b", "data": {"event": {"exception": {}}}},
        ],
    )
    def test_unusable_bodies_raise(self, body) -> None:
        with pytest.raises(EventError):
            parse_event(body, repository="a/b")

    def test_extract_sha(self) -> None:
        assert extract_sha("") == ""
        assert extract_sha("v1.2.3") == ""
        assert extract_sha("shop@ABCDEF1") == "abcdef1"


# --- signatures -------------------------------------------------------------------


class TestSignature:
    NOW = 1_800_000_000

    def _h(self, headers: dict[str, str]) -> dict[str, str]:
        return {k.lower(): v for k, v in headers.items()}

    def test_ido_scheme_signs_timestamp_and_raw_body(self) -> None:
        body = b'{"a":1}'
        h = self._h(sign("s3cret", body, self.NOW))
        assert verify_signature("s3cret", body, h, scheme="ido", now=self.NOW).ok
        assert not verify_signature("s3cret", body + b" ", h, scheme="ido", now=self.NOW).ok
        assert not verify_signature("other", body, h, scheme="ido", now=self.NOW).ok
        assert not verify_signature("s3cret", body, {}, scheme="ido", now=self.NOW).ok
        assert not verify_signature("", body, self._h(sign("", body, self.NOW)), scheme="ido").ok

    def test_timestamp_window_is_five_minutes(self) -> None:
        body = b"{}"
        h = self._h(sign("s3cret", body, self.NOW))
        assert verify_signature("s3cret", body, h, scheme="ido", now=self.NOW + 299).ok
        assert not verify_signature(
            "s3cret", body, h, scheme="ido", now=self.NOW + 301
        ).ok  # replay
        assert not verify_signature(
            "s3cret", body, h, scheme="ido", now=self.NOW - 301
        ).ok  # future-dated

    def test_timestamp_is_inside_the_mac(self) -> None:
        body = b"{}"
        h = self._h(sign("s3cret", body, self.NOW))
        h["x-ido-timestamp"] = str(self.NOW + 200)  # re-dated capture
        assert not verify_signature("s3cret", body, h, scheme="ido", now=self.NOW + 200).ok

    def test_missing_timestamp_refused(self) -> None:
        body = b"{}"
        h = self._h(sign("s3cret", body, self.NOW))
        del h["x-ido-timestamp"]
        assert not verify_signature("s3cret", body, h, scheme="ido", now=self.NOW).ok

    def test_sentry_scheme(self) -> None:
        body = b'{"a":1}'
        h = self._h(sign_sentry("s3cret", body, self.NOW))
        assert verify_signature("s3cret", body, h, scheme="sentry", now=self.NOW).ok
        assert not verify_signature("s3cret", body, h, scheme="sentry", now=self.NOW + 400).ok
        del h["sentry-hook-timestamp"]
        assert not verify_signature("s3cret", body, h, scheme="sentry", now=self.NOW).ok

    def test_replay_cache(self) -> None:
        from ido.prodfix.keys import ReplayCache

        cache = ReplayCache(window=60)
        assert cache.first_time("k:sig")
        assert not cache.first_time("k:sig")
        cache.forget("k:sig")
        assert cache.first_time("k:sig")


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

    def test_model_self_rating_counts_for_nothing(self) -> None:
        nothing = _signals(
            regression_proven=False,
            existing_tests_passed=False,
            verifier_agrees=False,
            frames_only=False,
            changed_lines=100,
            risky_paths=("x",),
            model_confidence=1.0,
        )
        assert score(nothing) == 0.0

    def test_model_self_rating_cannot_lift_a_score_to_the_threshold(self) -> None:
        # review finding: 0.86 measured + "I'm sure" used to reach 0.91
        almost = dict(changed_lines=74, risky_paths=())  # measured score just over 0.90
        low = score(_signals(**almost, model_confidence=0.0))  # type: ignore[arg-type]
        high = score(_signals(**almost, model_confidence=1.0))  # type: ignore[arg-type]
        assert low == high
        assert score(_signals(verifier_agrees=False, model_confidence=1.0)) < 0.90
        assert WEIGHTS["model_self_rating"] == 0.0

    def test_small_fix_curve(self) -> None:
        assert small_fix_value(20) == 1.0
        assert small_fix_value(50) == pytest.approx(0.5)
        assert small_fix_value(80) == 0.0


# --- policy ---------------------------------------------------------------------------

GHA = {"id": 15368, "slug": "github-actions"}


def _facts(**kw) -> StaticFacts:
    base = dict(
        kill_switch=False,
        kill_switch_detail="",
        opted_in=True,
        confidence=0.95,
        threshold=0.9,
        frames_only=True,
        path_problems=(),
        risky_paths=(),
        changed_lines=3,
        max_diff_lines=30,
        base_matches_deploy=True,
        required_checks=("ci",),
        trusted_origin=True,
        release_verified=True,
        frames_verified=True,
        test_vetted=True,
        regression_proven=True,
        release_fresh=True,
        fix_target_problem=None,
        constructs_checked=True,
        construct_problems=(),
        language_problem=None,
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
            ({"frames_only": False}, "fix_in_stack_frames"),
            ({"path_problems": ("Makefile is not source",)}, "source_files_only"),
            ({"required_checks": ()}, "required_checks"),
            ({"trusted_origin": False}, "trusted_origin"),
            ({"release_verified": False}, "release_verified"),
            ({"frames_verified": False}, "frames_verified"),
            ({"test_vetted": False}, "test_vetted"),
            ({"regression_proven": False}, "regression_proven"),
            ({"release_fresh": False}, "release_fresh"),
            ({"fix_target_problem": "under tests/"}, "fix_not_in_tests"),
            ({"constructs_checked": False}, "no_sensitive_constructs"),
            ({"construct_problems": ("the fix changes an import",)}, "no_sensitive_constructs"),
        ],
    )
    def test_each_gate_blocks_alone(self, change, gate) -> None:
        failed = [g.name for g in static_gates(_facts(**change)) if not g.ok]
        assert failed == [gate]

    def test_no_required_names_is_never_green(self) -> None:
        ok = {"name": "ci", "status": "completed", "conclusion": "success", "app": GHA}
        assert ci_state([ok], [], []).state == "none"  # reported, but nothing is required

    @pytest.mark.parametrize("conclusion", ["skipped", "neutral", "cancelled", "stale"])
    def test_skipped_or_neutral_required_check_is_not_a_pass(self, conclusion) -> None:
        run = {"name": "ci", "status": "completed", "conclusion": conclusion, "app": GHA}
        state = ci_state([run], [], ["ci"])
        assert state.state == "red" and conclusion in state.detail

    def test_ci_state(self) -> None:
        ok = {"name": "ci", "status": "completed", "conclusion": "success", "app": GHA}
        bad = {"name": "ci", "status": "completed", "conclusion": "failure", "app": GHA}
        running = {"name": "ci", "status": "in_progress", "app": GHA}
        assert ci_state([ok], [], ["ci"]).state == "green"
        assert ci_state([ok, bad], [], ["ci"]).state == "red"  # a failed re-run counts
        assert ci_state([running], [], ["ci"]).state == "pending"
        assert ci_state([], [], []).state == "none"
        assert ci_state([ok], [], ["ci", "deploy-preview"]).state == "pending"
        bot = {"login": "ci-bot"}
        apps = {"github-actions", "ci-bot"}
        err = {"context": "legacy", "state": "error", "creator": bot}
        good = {"context": "legacy", "state": "success", "creator": bot}
        assert ci_state([], [err], ["legacy"], apps).state == "red"
        assert ci_state([], [good], ["legacy"], apps).state == "green"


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
            ("tests/x.test.js", True),
            ("app/__tests__/cart.test.ts", True),
            ("tests/unit/foo_test.py", True),
            ("tests/pytest.py", False),
            ("pytest.py", False),
            ("tests/test.py", False),
            ("test_x.py", False),  # not under a tests directory
            ("src/test_x.py", False),
            ("tests/test_x.py\n", False),
            ("tests/test_x.pth", False),
            ("tests/x.spec.js", False),
            ("tests/my.helper.test.js", False),
            ("tests/x_tests.py", False),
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
        assert regression_command("tests/test_a.py") == ["ido-regression-run", "tests/test_a.py"]
        assert regression_command("t/a.test.js") == ["ido-regression-run", "t/a.test.js"]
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

    def test_safe_extract_skips_dot_git(self, tmp_path: Path) -> None:
        f = tarfile.TarInfo("top/.git/config")
        sandbox.safe_extract(_tar([f], {"top/.git/config": b"x"}), tmp_path)
        assert not (tmp_path / ".git").exists()


# --- the shared jail (real runs; this host has Landlock but no user namespaces) ----------

JAIL = sandbox.SandboxConfig(timeout_s=30, memory_mb=1024)
needs_jail = pytest.mark.skipif(
    bool(sandbox.sandbox_problem(JAIL)), reason="the Landlock jail is unavailable on this host"
)


def _repo_dir(tmp_path: Path) -> Path:
    """A run directory shaped like prove_fix makes them: <run>/repo."""
    run = tmp_path / "run-1"
    (run / "repo").mkdir(parents=True)
    return run / "repo"


def _py(tmp_path: Path, code: str, cfg: sandbox.SandboxConfig = JAIL) -> sandbox.RunResult:
    return sandbox.run_sandboxed(["python", "-c", code], _repo_dir(tmp_path), cfg=cfg)


@needs_jail
class TestJail:
    def test_runs_in_the_jail_with_landlock_and_seccomp(self, tmp_path: Path) -> None:
        r = _py(tmp_path, "print('hi')")
        assert r.passed, r.output
        assert "seccomp" in r.isolation and "landlock" in r.isolation and "rlimits" in r.isolation

    def test_env_is_scrubbed(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setenv("IDO_LLM_API_KEY", "sk-should-never-leak")
        r = _py(tmp_path, "import os; print(sorted(os.environ))")
        assert r.passed, r.output
        assert "IDO_LLM_API_KEY" not in r.output and "sk-should" not in r.output

    def test_parent_proc_environ_is_unreadable(self, tmp_path: Path, monkeypatch) -> None:
        # review finding: /proc/<parent>/environ leaked the worker's keys
        monkeypatch.setenv("IDO_TEST_PARENT_SECRET", "parent-secret-value")
        import os

        code = (
            "import os\n"
            f"pid = {os.getpid()}\n"
            "paths = (f'/proc/{pid}/environ', f'/proc/{os.getppid()}/environ', '/proc/1/environ')\n"
            "for path in paths:\n"
            "    try:\n"
            "        print(open(path, 'rb').read()[:200])\n"
            "    except OSError as e:\n"
            "        print('DENIED', type(e).__name__)\n"
        )
        r = _py(tmp_path, code)
        assert "parent-secret-value" not in r.output
        assert r.output.count("DENIED") == 3, r.output

    def test_python_network_is_blocked(self, tmp_path: Path) -> None:
        code = (
            "import socket\n"
            "try:\n"
            "    socket.create_connection(('1.1.1.1', 53), timeout=2)\n"
            "    print('CONNECTED')\n"
            "except OSError as e:\n"
            "    print('BLOCKED', e)\n"
        )
        r = _py(tmp_path, code)
        assert "BLOCKED" in r.output and "CONNECTED" not in r.output

    def test_ctypes_and_subprocess_cannot_open_a_socket(self, tmp_path: Path) -> None:
        # review finding: the old guard was a Python monkeypatch; native code bypassed it
        code = (
            "import ctypes, subprocess, sys\n"
            "libc = ctypes.CDLL(None, use_errno=True)\n"
            "print('CTYPES', libc.socket(2, 1, 0), ctypes.get_errno())\n"
            "child = 'import socket; socket.socket()'\n"
            "p = subprocess.run([sys.executable, '-c', child], capture_output=True, text=True)\n"
            "print('CHILD', p.returncode, 'PermissionError' in p.stderr)\n"
        )
        r = _py(tmp_path, code)
        assert "CTYPES -1 13" in r.output, r.output  # EACCES
        assert "CHILD 1 True" in r.output, r.output

    def test_node_has_no_network(self, tmp_path: Path) -> None:
        import shutil as _sh

        if _sh.which("node") is None:
            pytest.skip("node not installed")
        js = (
            "const net = require('net');"
            "const s = net.connect(53, '1.1.1.1');"
            "s.on('connect', () => { console.log('CONNECTED'); process.exit(0); });"
            "s.on('error', e => { console.log('BLOCKED', e.code); process.exit(3); });"
        )
        r = sandbox.run_sandboxed(["node", "-e", js], _repo_dir(tmp_path), cfg=JAIL)
        assert "CONNECTED" not in r.output and not r.passed, r.output

    def test_repo_is_read_only_and_home_is_scratch(self, tmp_path: Path) -> None:
        code = (
            "import os\n"
            "try:\n"
            "    open('marker', 'w').write('x')\n"
            "    print('WROTE-REPO')\n"
            "except OSError:\n"
            "    print('REPO-RO')\n"
            "open(os.path.join(os.environ['HOME'], 'ok'), 'w').write('x')\n"
            "print('HOME-OK')\n"
        )
        r = _py(tmp_path, code)
        assert "REPO-RO" in r.output and "HOME-OK" in r.output, r.output

    def test_setsid_cannot_escape_the_group_kill(self, tmp_path: Path) -> None:
        # review finding: a child that called setsid() survived killpg
        # the jail's own process already leads a session, so test a forked child
        code = (
            "import os\n"
            "r, w = os.pipe()\n"
            "if os.fork() == 0:\n"
            "    try:\n"
            "        os.setsid(); os.write(w, b'ESCAPED')\n"
            "    except OSError as e:\n"
            "        os.write(w, f'DENIED {e.errno}'.encode())\n"
            "    os._exit(0)\n"
            "os.wait(); print(os.read(r, 100).decode())\n"
        )
        r = _py(tmp_path, code)
        assert "DENIED 1" in r.output and "ESCAPED" not in r.output, r.output

    def test_fork_bomb_stops_at_nproc(self, tmp_path: Path) -> None:
        code = (
            "import os\n"
            "n = 0\n"
            "try:\n"
            "    for _ in range(500):\n"
            "        if os.fork() == 0:\n"
            "            import time; time.sleep(5); os._exit(0)\n"
            "        n += 1\n"
            "except OSError as e:\n"
            "    print('LIMIT', n, e.errno)\n"
        )
        cfg = sandbox.SandboxConfig(timeout_s=20, memory_mb=1024, max_processes=8)
        r = _py(tmp_path, code, cfg)
        assert "LIMIT" in r.output, r.output
        assert int(r.output.split("LIMIT", 1)[1].split()[0]) <= 8

    def test_timeout_kills(self, tmp_path: Path) -> None:
        cfg = sandbox.SandboxConfig(timeout_s=5, memory_mb=1024)
        r = _py(tmp_path, "while True: pass", cfg)
        assert r.timed_out and not r.passed

    def test_unknown_program_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(ValueError):
            sandbox.run_sandboxed(["no-such-tool-xyz"], _repo_dir(tmp_path), cfg=JAIL)


class TestJailFailsClosed:
    def test_unavailable_jail_runs_nothing(self, tmp_path: Path, monkeypatch) -> None:
        monkeypatch.setattr(sandbox, "sandbox_problem", lambda cfg: "landlock not available")
        marker = tmp_path / "ran"
        with pytest.raises(sandbox.SandboxUnavailable):
            sandbox.run_sandboxed(
                ["python", "-c", f"open({str(marker)!r}, 'w')"], _repo_dir(tmp_path), cfg=JAIL
            )
        assert not marker.exists()

    def test_landlock_is_always_required(self) -> None:
        from types import SimpleNamespace

        cfg = sandbox.SandboxConfig.from_settings(SimpleNamespace(proof_require_landlock=False))
        assert cfg.jail_options().require_landlock is True

    def test_no_netns_setting_left(self) -> None:
        from ido.core.config import Settings

        assert not any("netns" in name for name in Settings.model_fields)

    def test_proof_without_the_jail_is_not_proven(self, monkeypatch) -> None:
        monkeypatch.setattr(sandbox, "sandbox_problem", lambda cfg: "landlock not available")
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
            runner=default_runner(JAIL),
        )
        assert not proof.ran and not proof.regression_proven
        assert "unavailable" in proof.note

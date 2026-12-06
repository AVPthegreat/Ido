"""Proof sandbox: no network, no secrets, read-only repo, limits, fail closed.

These run the real local jail (Landlock + seccomp). On a host where it cannot
be set up they are skipped, and the proof stage itself refuses to run there
(test_proof_stage covers that path with a faked probe).
"""

from __future__ import annotations

import os
import sys
import textwrap
from pathlib import Path

import pytest

from ido.proof import sandbox
from ido.proof._jail import seccomp_program
from ido.proof.sandbox import SandboxLimits, jail_probe, run_jail

JAIL_PROBLEM = jail_probe(True)
requires_jail = pytest.mark.skipif(bool(JAIL_PROBLEM), reason=f"jail unavailable: {JAIL_PROBLEM}")

SECRET = "sk-ido-test-secret-4d1f"


def _run_py(tmp_path: Path, code: str, *, timeout: float = 20.0, **limits) -> tuple[str, object]:
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "probe.py").write_text(textwrap.dedent(code), encoding="utf-8")
    res = run_jail(
        [sys.executable, "-u", "probe.py"],
        cwd=repo,
        ro=[repo, Path(sys.prefix), Path(sys.base_prefix)],
        scratch=tmp_path / "scratch",
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "scratch")},
        limits=SandboxLimits(timeout_s=timeout, **limits),
    )
    return res.output, res


@requires_jail
class TestJailIsolation:
    def test_every_layer_is_applied(self, tmp_path: Path) -> None:
        _out, res = _run_py(tmp_path, "print('hi')")
        assert res.returncode == 0  # type: ignore[attr-defined]
        iso = res.isolation  # type: ignore[attr-defined]
        assert "seccomp" in iso and "rlimits" in iso
        assert any(x.startswith("landlock-abi") for x in iso)

    def test_network_gets_nothing(self, tmp_path: Path) -> None:
        out, _ = _run_py(
            tmp_path,
            """
            import socket
            for fam in (socket.AF_INET, socket.AF_INET6, socket.AF_UNIX):
                try:
                    socket.socket(fam)
                    print("OPEN", fam)
                except OSError as exc:
                    print("BLOCKED", fam, exc.errno)
            try:
                socket.create_connection(("1.1.1.1", 80), timeout=2)
                print("CONNECTED")
            except OSError:
                print("NO-CONNECT")
            try:
                socket.getaddrinfo("example.com", 80)
                print("DNS-OK")
            except OSError:
                print("NO-DNS")
            """,
        )
        assert "OPEN" not in out and "CONNECTED" not in out and "DNS-OK" not in out
        assert out.count("BLOCKED") == 3 and "NO-CONNECT" in out and "NO-DNS" in out

    def test_subprocess_network_tools_get_nothing(self, tmp_path: Path) -> None:
        out, _ = _run_py(
            tmp_path,
            """
            import subprocess, shutil
            curl = shutil.which("curl")
            if curl:
                r = subprocess.run([curl, "-sS", "-m", "3", "http://1.1.1.1"],
                                   capture_output=True, text=True)
                print("CURL-RC", r.returncode)
            else:
                print("CURL-RC none")
            """,
        )
        assert "CURL-RC 0" not in out

    def test_env_has_no_secrets(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("IDO_LLM_API_KEY", SECRET)
        monkeypatch.setenv("IDO_GITHUB_WEBHOOK_SECRET", SECRET)
        out, _ = _run_py(
            tmp_path,
            """
            import os
            print("ENV", sorted(os.environ))
            print("VALUES", list(os.environ.values()))
            """,
        )
        assert SECRET not in out
        assert "IDO_LLM_API_KEY" not in out

    def test_parent_process_env_and_home_are_unreadable(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # the secret is in THIS process's environ: /proc/<pid>/environ is the
        # classic way around a clean child env
        monkeypatch.setenv("IDO_LLM_API_KEY", SECRET)
        os.environ["IDO_LLM_API_KEY"] = SECRET
        secret_file = tmp_path / ".env"
        secret_file.write_text(f"IDO_LLM_API_KEY={SECRET}\n", encoding="utf-8")
        out, _ = _run_py(
            tmp_path,
            f"""
            import os
            for path in ("/proc/{os.getpid()}/environ", "/proc/1/environ",
                         "/proc/{os.getpid()}/cmdline", {str(secret_file)!r},
                         os.path.expanduser("~faurus/.bashrc"), "/etc/shadow"):
                try:
                    print("READ", path, open(path, "rb").read()[:200])
                except OSError as exc:
                    print("DENIED", path, exc.errno)
            """,
        )
        assert SECRET not in out
        assert "READ /proc" not in out

    def test_repo_is_read_only_and_scratch_is_writable(self, tmp_path: Path) -> None:
        out, _ = _run_py(
            tmp_path,
            f"""
            for path in ("probe.py", "new.txt", {str(tmp_path / "outside.txt")!r}):
                try:
                    open(path, "a").write("x")
                    print("WROTE", path)
                except OSError as exc:
                    print("DENIED", path, exc.errno)
            open({str(tmp_path / "scratch" / "ok.txt")!r}, "w").write("ok")
            print("SCRATCH-OK")
            """,
        )
        assert "WROTE" not in out
        assert "SCRATCH-OK" in out
        assert not (tmp_path / "outside.txt").exists()

    def test_cannot_signal_or_trace_outside(self, tmp_path: Path) -> None:
        out, _ = _run_py(
            tmp_path,
            f"""
            import os, signal
            try:
                os.kill({os.getpid()}, 0)
                print("SIGNAL-OK")
            except OSError as exc:
                print("SIGNAL-DENIED", exc.errno)
            try:
                os.setsid()
                print("SETSID-OK")
            except OSError as exc:
                print("SETSID-DENIED", exc.errno)
            """,
        )
        assert "SETSID-OK" not in out
        assert "SIGNAL-OK" not in out

    def test_time_limit_kills_the_run(self, tmp_path: Path) -> None:
        out, res = _run_py(tmp_path, "while True:\n    pass\n", timeout=2.0)
        assert res.timed_out  # type: ignore[attr-defined]
        assert res.returncode is None  # type: ignore[attr-defined]
        assert res.duration_s < 10  # type: ignore[attr-defined]

    def test_memory_limit(self, tmp_path: Path) -> None:
        out, res = _run_py(
            tmp_path,
            """
            try:
                blob = bytearray(2 * 1024 * 1024 * 1024)
                print("ALLOCATED")
            except MemoryError:
                print("MEMORY-LIMITED")
            """,
            memory_mb=512,
        )
        assert "ALLOCATED" not in out

    def test_output_is_capped(self, tmp_path: Path) -> None:
        out, _ = _run_py(tmp_path, "print('x' * 2_000_000)", output_bytes=5000)
        assert len(out) < 6000
        assert "truncated" in out


class TestFailClosed:
    def test_helper_failure_means_nothing_runs(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        fake = tmp_path / "fake_jail.py"
        fake.write_text(
            "import sys\nprint('ido-jail: FAILED OSError: landlock not available', "
            "file=sys.stderr)\nsys.exit(125)\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(sandbox, "JAIL_SCRIPT", fake)
        repo = tmp_path / "repo"
        repo.mkdir()
        res = run_jail(
            ["/bin/echo", "ran"],
            cwd=repo,
            ro=[repo],
            scratch=tmp_path / "s",
            env={},
            limits=SandboxLimits(timeout_s=5),
        )
        assert not res.ran
        assert "landlock not available" in res.error
        assert "ran" not in res.output

    def test_seccomp_program_shape(self) -> None:
        for machine in ("aarch64", "x86_64"):
            prog = seccomp_program(machine)
            assert len(prog) % 8 == 0
            assert 10 < len(prog) // 8 < 256  # sock_fprog.len: non-zero, far below BPF_MAXINSNS

    def test_unknown_backend_is_refused(self) -> None:
        from ido.proof.stage import ProofConfig, sandbox_unavailable

        assert "unknown sandbox backend" in sandbox_unavailable(ProofConfig(sandbox="none"))

"""gVisor for the docker proof backend (IDO_PROOF_DOCKER_RUNTIME).

No real docker: `docker run` and `docker info` are faked. What must hold:
--runtime is on the command line only when a runtime is set; every other
isolation flag is unchanged; an unknown runtime is refused when settings load;
runsc missing from `docker info` means no proof runs (never a runc fallback);
check-config and /readyz say so.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
from pydantic import ValidationError

from ido.core.config import Settings
from ido.proof import sandbox, stage
from ido.proof.sandbox import SandboxLimits, docker_runtime_problem, run_docker
from ido.proof.stage import ProofConfig, proof_sandbox_warning, sandbox_unavailable

# every isolation flag the docker backend had before runtimes existed
BASE_FLAGS = [
    ["--rm"],
    ["--network", "none"],
    ["--read-only"],
    ["--cap-drop", "ALL"],
    ["--security-opt", "no-new-privileges"],
    ["--user", "65534:65534"],
    ["--pids-limit", "64"],
    ["--memory", "1024m"],
    ["--memory-swap", "1024m"],
    ["--cpus", "1"],
    ["--ulimit", f"fsize={8 * 1024 * 1024}"],
    ["--tmpfs", "/tmp:rw,size=64m"],
    ["--tmpfs", "/scratch:rw,size=64m,uid=65534,gid=65534,mode=0700"],
    ["-w", "/work"],
]


class _FakeProc:
    def __init__(self, returncode: int = 1) -> None:
        self.returncode = returncode
        self.pid = 999_999

    def wait(self, timeout: float | None = None) -> int:
        return self.returncode


def _run(monkeypatch, tmp_path: Path, runtime: str, returncode: int = 1):
    seen: list[list[str]] = []

    def fake_popen(cmd, **kwargs):
        seen.append(list(cmd))
        return _FakeProc(returncode)

    monkeypatch.setattr(sandbox.subprocess, "Popen", fake_popen)
    repo = tmp_path / "repo"
    repo.mkdir(parents=True)
    res = run_docker(
        ["python", "-c", "pass"],
        image="python:3.12-slim",
        repo=repo,
        scratch=tmp_path / "scratch",
        mounts=[(tmp_path, "/support")],
        env={},
        limits=SandboxLimits(),
        runtime=runtime,
    )
    assert len(seen) == 1
    return seen[0], res


def _has(cmd: list[str], flag: list[str]) -> bool:
    n = len(flag)
    return any(cmd[i : i + n] == flag for i in range(len(cmd) - n + 1))


def _image_at(cmd: list[str]) -> int:
    return cmd.index("python:3.12-slim")


class TestCommandLine:
    def test_no_runtime_flag_by_default(self, monkeypatch, tmp_path) -> None:
        cmd, res = _run(monkeypatch, tmp_path, "")
        assert not any(a.startswith("--runtime") for a in cmd)
        assert not any(i.startswith("runtime-") for i in res.isolation)

    @pytest.mark.parametrize("runtime", ["runc", "runsc"])
    def test_runtime_flag_when_set(self, monkeypatch, tmp_path, runtime) -> None:
        cmd, res = _run(monkeypatch, tmp_path, runtime)
        assert cmd[:3] == ["docker", "run", "--rm"]
        assert [a for a in cmd if a.startswith("--runtime")] == [f"--runtime={runtime}"]
        # a docker option, before the image: never an argument of the test command
        assert cmd.index(f"--runtime={runtime}") < _image_at(cmd)
        assert f"runtime-{runtime}" in res.isolation

    @pytest.mark.parametrize("runtime", ["", "runc", "runsc"])
    def test_isolation_flags_unchanged(self, monkeypatch, tmp_path, runtime) -> None:
        cmd, res = _run(monkeypatch, tmp_path, runtime)
        image = _image_at(cmd)
        for flag in BASE_FLAGS:
            assert _has(cmd[:image], flag), flag
        repo = tmp_path / "repo"
        assert _has(cmd[:image], ["-v", f"{repo}:/work:ro"])
        assert _has(cmd[:image], ["-v", f"{tmp_path}:/support:ro"])
        for layer in ("container", "network-none", "read-only", "cap-drop-all"):
            assert layer in res.isolation

    def test_flags_differ_only_by_the_runtime(self, monkeypatch, tmp_path) -> None:
        plain, _ = _run(monkeypatch, tmp_path / "a", "")
        gvisor, _ = _run(monkeypatch, tmp_path / "b", "runsc")

        def normal(cmd: list[str], root: Path) -> list[str]:
            # the container name and paths differ per run, nothing else may
            out = [a.replace(str(root), "<tmp>") for a in cmd]
            out[out.index("--name") + 1] = "<name>"
            return out

        gvisor_n = normal(gvisor, tmp_path / "b")
        gvisor_n.remove("--runtime=runsc")
        assert gvisor_n == normal(plain, tmp_path / "a")

    def test_docker_refusing_the_runtime_runs_nothing(self, monkeypatch, tmp_path) -> None:
        # docker exits 125 for an unknown runtime: an error, not a test result
        _, res = _run(monkeypatch, tmp_path, "runsc", returncode=125)
        assert not res.ran
        assert res.error.startswith("docker run failed")


class TestSetting:
    @pytest.mark.parametrize("value", ["", "runc", "runsc", " runsc "])
    def test_allowed(self, value) -> None:
        s = Settings(proof_docker_runtime=value)
        assert s.proof_docker_runtime == value.strip()

    @pytest.mark.parametrize("value", ["kata", "RUNSC", "runsc --debug", "io.containerd.runc.v2"])
    def test_anything_else_refused(self, value) -> None:
        with pytest.raises(ValidationError, match="must be empty, runc or runsc"):
            Settings(proof_docker_runtime=value)

    def test_env_var(self, monkeypatch) -> None:
        monkeypatch.setenv("IDO_PROOF_DOCKER_RUNTIME", "runsc")
        assert Settings().proof_docker_runtime == "runsc"
        monkeypatch.setenv("IDO_PROOF_DOCKER_RUNTIME", "gvisor")
        with pytest.raises(ValidationError):
            Settings()

    def test_reaches_proof_config(self) -> None:
        pc = ProofConfig.from_settings(
            Settings(proof_sandbox="docker", proof_docker_runtime="runsc")
        )
        assert pc.docker_runtime == "runsc"
        assert ProofConfig.from_settings(Settings()).docker_runtime == ""


def _fake_info(monkeypatch, runtimes: dict | None, *, returncode: int = 0, calls=None):
    def fake_run(cmd, **kwargs):
        if calls is not None:
            calls.append(cmd)
        assert cmd[1:] == ["info", "--format", "{{json .Runtimes}}"]
        return subprocess.CompletedProcess(
            cmd, returncode, stdout=json.dumps(runtimes), stderr="daemon down"
        )

    monkeypatch.setattr(sandbox.subprocess, "run", fake_run)
    monkeypatch.setattr(stage.shutil, "which", lambda name: f"/usr/bin/{name}")
    sandbox._runtime_checks.clear()


RUNC_ONLY = {"runc": {"path": "runc"}, "io.containerd.runc.v2": {"path": "runc"}}
WITH_RUNSC = {**RUNC_ONLY, "runsc": {"path": "/usr/local/bin/runsc"}}


class TestFailClosed:
    def test_runsc_missing_means_unavailable(self, monkeypatch, caplog) -> None:
        _fake_info(monkeypatch, RUNC_ONLY)
        problem = sandbox_unavailable(ProofConfig(sandbox="docker", docker_runtime="runsc"))
        assert "docker runtime 'runsc' is not installed" in problem
        assert "io.containerd.runc.v2, runc" in problem
        assert "proofs will be skipped" in caplog.text

    def test_runsc_present_is_available(self, monkeypatch) -> None:
        _fake_info(monkeypatch, WITH_RUNSC)
        assert sandbox_unavailable(ProofConfig(sandbox="docker", docker_runtime="runsc")) == ""

    def test_default_runtime_never_asks_docker(self, monkeypatch) -> None:
        calls: list = []
        _fake_info(monkeypatch, RUNC_ONLY, calls=calls)
        assert sandbox_unavailable(ProofConfig(sandbox="docker")) == ""
        assert calls == []

    def test_docker_info_failing_is_unavailable(self, monkeypatch) -> None:
        _fake_info(monkeypatch, None, returncode=1)
        problem = docker_runtime_problem("runsc")
        assert "cannot check for docker runtime 'runsc'" in problem
        assert "daemon down" in problem

    def test_docker_cli_missing_is_unavailable(self, monkeypatch) -> None:
        def missing(cmd, **kwargs):
            raise FileNotFoundError(cmd[0])

        monkeypatch.setattr(sandbox.subprocess, "run", missing)
        sandbox._runtime_checks.clear()
        assert "docker CLI not found" in docker_runtime_problem("runsc", "nodocker")

    def test_answer_cached_then_rechecked(self, monkeypatch) -> None:
        calls: list = []
        _fake_info(monkeypatch, RUNC_ONLY, calls=calls)
        assert docker_runtime_problem("runsc")
        assert docker_runtime_problem("runsc")
        assert len(calls) == 1
        # runsc installed later: picked up once the cached answer expires
        monkeypatch.setattr(sandbox, "_RUNTIME_CHECK_TTL_S", 0.0)
        _fake_info(monkeypatch, WITH_RUNSC, calls=calls)
        assert docker_runtime_problem("runsc") == ""


class TestVisible:
    def _settings(self, **kw) -> Settings:
        base = {"proof_enabled": True, "proof_sandbox": "docker", "proof_docker_runtime": "runsc"}
        return Settings(**{**base, **kw})

    def test_warning_when_runsc_missing(self, monkeypatch) -> None:
        _fake_info(monkeypatch, RUNC_ONLY)
        warning = proof_sandbox_warning(self._settings())
        assert warning.startswith("IDO_PROOF_DOCKER_RUNTIME=runsc but docker runtime 'runsc'")
        assert "proofs are skipped (fail closed)" in warning

    def test_no_warning_otherwise(self, monkeypatch) -> None:
        _fake_info(monkeypatch, WITH_RUNSC)
        assert proof_sandbox_warning(self._settings()) == ""
        _fake_info(monkeypatch, RUNC_ONLY)
        assert proof_sandbox_warning(self._settings(proof_enabled=False)) == ""
        assert proof_sandbox_warning(self._settings(proof_sandbox="jail")) == ""
        assert proof_sandbox_warning(self._settings(proof_docker_runtime="")) == ""

    def test_readyz_lists_it(self, monkeypatch) -> None:
        from ido.api.routers import health
        from ido.proof import jobs

        monkeypatch.setattr(jobs, "proof_worker_warning", lambda s: "")
        monkeypatch.setattr(stage, "proof_sandbox_warning", lambda s: "runsc missing")
        assert health._warnings() == ["runsc missing"]

    @pytest.mark.parametrize(
        ("env", "expected"),
        [
            ({}, "proof.sandbox         = jail"),
            (
                {"IDO_PROOF_SANDBOX": "docker"},
                "proof.sandbox         = docker, runtime default (runc)",
            ),
            (
                {"IDO_PROOF_SANDBOX": "docker", "IDO_PROOF_DOCKER_RUNTIME": "runsc"},
                "proof.sandbox         = docker, runtime runsc, gVisor",
            ),
        ],
    )
    def test_check_config_prints_backend_and_runtime(
        self, monkeypatch, capsys, env, expected
    ) -> None:
        from ido.cli import main
        from ido.core.config import get_settings

        for key, value in env.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(sys, "argv", ["ido", "check-config"])
        get_settings.cache_clear()
        try:
            main()
        finally:
            get_settings.cache_clear()
        assert expected in capsys.readouterr().out

    def test_check_config_warns(self, monkeypatch, capsys) -> None:
        from ido.cli import main
        from ido.core.config import get_settings
        from ido.proof import jobs

        _fake_info(monkeypatch, RUNC_ONLY)
        monkeypatch.setattr(jobs, "proof_worker_warning", lambda s: "")
        for key, value in {
            "IDO_PROOF_ENABLED": "true",
            "IDO_PROOF_SANDBOX": "docker",
            "IDO_PROOF_DOCKER_RUNTIME": "runsc",
        }.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(sys, "argv", ["ido", "check-config"])
        get_settings.cache_clear()
        try:
            main()
        finally:
            get_settings.cache_clear()
        assert "WARNING: IDO_PROOF_DOCKER_RUNTIME=runsc but" in capsys.readouterr().out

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


class _FakeRedis:
    """GET / SET of the few keys these tests touch."""

    def __init__(self) -> None:
        self.data: dict[str, str] = {}
        self.ttl: dict[str, int | None] = {}

    def set(self, key: str, value: str, ex: int | None = None) -> None:
        self.data[key] = value
        self.ttl[key] = ex

    def get(self, key: str) -> str | None:
        return self.data.get(key)


class _DownRedis:
    def get(self, key: str) -> str | None:
        raise ConnectionError("redis down at 10.0.0.5")

    def set(self, *a, **k) -> None:
        raise ConnectionError("redis down")


def _settings(**kw) -> Settings:
    base = {"proof_enabled": True, "proof_sandbox": "docker", "proof_docker_runtime": "runsc"}
    return Settings(**{**base, **kw})


def _no_docker(monkeypatch) -> None:
    """The API / CLI process: any docker call fails the test."""

    def boom(*a, **k):
        pytest.fail("ran docker outside the proof worker")

    monkeypatch.setattr(sandbox.subprocess, "run", boom)
    monkeypatch.setattr(stage.shutil, "which", boom)


class TestWorkerReport:
    """The proof worker runs the check and stores state + time in Redis
    (never Docker's error text); /readyz and check-config only read it."""

    def test_worker_stores_missing(self, monkeypatch) -> None:
        from ido.proof.runtime_status import publish_runtime_check, status_key

        _fake_info(monkeypatch, RUNC_ONLY)
        conn = _FakeRedis()
        assert publish_runtime_check(_settings(), connection=conn, now=1000.0) == "missing"
        stored = json.loads(conn.data[status_key(_settings())])
        assert stored == {"state": "missing", "runtime": "runsc", "checked_at": 1000.0}
        assert conn.ttl[status_key(_settings())]

    @pytest.mark.parametrize(
        ("runtimes", "returncode", "state"),
        [(WITH_RUNSC, 0, "ok"), (None, 1, "cannot-check")],
    )
    def test_worker_stores_state_only(self, monkeypatch, runtimes, returncode, state) -> None:
        from ido.proof.runtime_status import publish_runtime_check, status_key

        _fake_info(monkeypatch, runtimes, returncode=returncode)
        conn = _FakeRedis()
        assert publish_runtime_check(_settings(), connection=conn) == state
        raw = conn.data[status_key(_settings())]
        assert "daemon down" not in raw  # docker's stderr stays in the worker log

    def test_worker_without_docker_cli_cannot_check(self, monkeypatch) -> None:
        from ido.proof.runtime_status import publish_runtime_check

        monkeypatch.setattr(stage.shutil, "which", lambda name: None)
        sandbox._runtime_checks.clear()
        assert publish_runtime_check(_settings(), connection=_FakeRedis()) == "cannot-check"

    @pytest.mark.parametrize(
        "kw",
        [{"proof_enabled": False}, {"proof_sandbox": "jail"}, {"proof_docker_runtime": ""}],
    )
    def test_nothing_to_report(self, monkeypatch, kw) -> None:
        from ido.proof.runtime_status import publish_runtime_check

        _no_docker(monkeypatch)
        conn = _FakeRedis()
        assert publish_runtime_check(_settings(**kw), connection=conn) == ""
        assert conn.data == {}

    def test_redis_down_never_raises(self, monkeypatch) -> None:
        from ido.proof.runtime_status import publish_runtime_check

        _fake_info(monkeypatch, WITH_RUNSC)
        assert publish_runtime_check(_settings(), connection=_DownRedis()) == ""

    def test_proof_worker_maintenance_publishes(self, monkeypatch) -> None:
        from ido.proof import runtime_status
        from ido.queue import worker as worker_mod

        seen: list = []
        monkeypatch.setattr(
            runtime_status, "publish_runtime_check", lambda s, connection=None: seen.append(s)
        )
        monkeypatch.setattr(worker_mod.Worker, "run_maintenance_tasks", lambda self: None)
        monkeypatch.setattr(worker_mod, "get_settings", lambda: _settings(paused=True))
        fake = worker_mod.IdoWorker.__new__(worker_mod.IdoWorker)
        fake.connection = None
        for serves, expected in ((False, 0), (True, 1)):
            seen.clear()
            monkeypatch.setattr(worker_mod, "serves_proof_queue", lambda w, s, v=serves: v)
            fake.run_maintenance_tasks()
            assert len(seen) == expected


class TestVisible:
    def _report(self, conn: _FakeRedis, state: str, *, checked_at: float, runtime="runsc"):
        from ido.proof.runtime_status import status_key

        conn.set(
            status_key(_settings()),
            json.dumps({"state": state, "runtime": runtime, "checked_at": checked_at}),
        )

    def test_never_runs_docker(self, monkeypatch) -> None:
        _no_docker(monkeypatch)
        conn = _FakeRedis()
        warning = proof_sandbox_warning(_settings(), connection=conn)
        assert warning.startswith(
            "IDO_PROOF_DOCKER_RUNTIME=runsc: not checked yet (the proof worker reports it)"
        )

    def test_missing_reported_by_worker(self, monkeypatch) -> None:
        import time

        _no_docker(monkeypatch)
        conn = _FakeRedis()
        self._report(conn, "missing", checked_at=time.time() - 130)
        warning = proof_sandbox_warning(_settings(), connection=conn)
        assert warning.startswith(
            "IDO_PROOF_DOCKER_RUNTIME=runsc: not installed (checked by the proof worker 2 min ago"
        )
        assert "fail closed" in warning

    def test_cannot_check_reported_by_worker(self, monkeypatch) -> None:
        import time

        _no_docker(monkeypatch)
        conn = _FakeRedis()
        self._report(conn, "cannot-check", checked_at=time.time())
        assert "could not check (checked by the proof worker 0 min ago" in (
            proof_sandbox_warning(_settings(), connection=conn)
        )

    def test_ok_is_no_warning(self, monkeypatch) -> None:
        import time

        _no_docker(monkeypatch)
        conn = _FakeRedis()
        self._report(conn, "ok", checked_at=time.time())
        assert proof_sandbox_warning(_settings(), connection=conn) == ""
        assert stage.runtime_report(_settings(), connection=conn)[1].startswith("ok (checked")

    def test_stale_report_is_unknown(self, monkeypatch) -> None:
        import time

        _no_docker(monkeypatch)
        conn = _FakeRedis()
        self._report(conn, "ok", checked_at=time.time() - 601)
        assert stage.runtime_report(_settings(), connection=conn) == (
            "unknown",
            stage.NOT_CHECKED,
        )

    def test_report_for_another_runtime_is_unknown(self, monkeypatch) -> None:
        import time

        _no_docker(monkeypatch)
        conn = _FakeRedis()
        self._report(conn, "ok", checked_at=time.time(), runtime="runc")
        assert stage.runtime_report(_settings(), connection=conn)[0] == "unknown"

    def test_redis_down_is_unknown_without_details(self, monkeypatch) -> None:
        _no_docker(monkeypatch)
        warning = proof_sandbox_warning(_settings(), connection=_DownRedis())
        assert "unknown (could not read the proof worker's report: ConnectionError)" in warning
        assert "10.0.0.5" not in warning

    def test_no_warning_otherwise(self, monkeypatch) -> None:
        _no_docker(monkeypatch)
        conn = _FakeRedis()
        assert proof_sandbox_warning(_settings(proof_enabled=False), connection=conn) == ""
        assert proof_sandbox_warning(_settings(proof_docker_runtime=""), connection=conn) == ""
        assert (
            proof_sandbox_warning(
                _settings(proof_sandbox="jail", proof_docker_runtime=""), connection=conn
            )
            == ""
        )

    def test_runtime_ignored_for_jail(self, monkeypatch) -> None:
        _no_docker(monkeypatch)
        warning = proof_sandbox_warning(_settings(proof_sandbox="jail"), connection=_FakeRedis())
        assert warning == (
            "IDO_PROOF_DOCKER_RUNTIME=runsc is ignored: the proof sandbox is jail "
            "(set IDO_PROOF_SANDBOX=docker to use it)"
        )

    def test_readyz_lists_it(self, monkeypatch) -> None:
        from ido.api.routers import health
        from ido.proof import jobs

        monkeypatch.setattr(jobs, "proof_worker_warning", lambda s: "")
        monkeypatch.setattr(stage, "proof_sandbox_warning", lambda s: "runsc missing")
        assert health._warnings() == ["runsc missing"]

    def test_readyz_never_runs_docker(self, monkeypatch) -> None:
        """/readyz end to end with runsc configured: no docker call, only the
        Redis read; the worker's state shows, Docker's text never does."""
        import time

        from fastapi.testclient import TestClient

        from ido.api.deps import ComponentHealth, db_readiness, redis_readiness
        from ido.api.routers import health
        from ido.core.config import get_settings
        from ido.proof import jobs, runtime_status

        _no_docker(monkeypatch)
        conn = _FakeRedis()
        self._report(conn, "missing", checked_at=time.time())
        monkeypatch.setattr(runtime_status, "_redis", lambda s: conn)
        monkeypatch.setattr(jobs, "proof_worker_warning", lambda s: "")
        for key, value in {
            "IDO_PROOF_ENABLED": "true",
            "IDO_PROOF_SANDBOX": "docker",
            "IDO_PROOF_DOCKER_RUNTIME": "runsc",
        }.items():
            monkeypatch.setenv(key, value)
        from fastapi import FastAPI

        app = FastAPI()
        app.include_router(health.router)
        app.dependency_overrides[db_readiness] = lambda: ComponentHealth("postgres", True)
        app.dependency_overrides[redis_readiness] = lambda: ComponentHealth("redis", True)
        get_settings.cache_clear()
        try:
            body = TestClient(app).get("/readyz").json()
        finally:
            get_settings.cache_clear()
        assert body["info"]["proof_runtime_check"].startswith("not installed (checked by")
        assert any("runsc: not installed" in w for w in body["warnings"])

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
        from ido.proof import runtime_status

        monkeypatch.setattr(runtime_status, "_redis", lambda s: _FakeRedis())
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(sys, "argv", ["ido", "check-config"])
        get_settings.cache_clear()
        try:
            main()
        finally:
            get_settings.cache_clear()
        assert expected in capsys.readouterr().out

    def _check_config(self, monkeypatch, capsys, env: dict[str, str]) -> str:
        from ido.cli import main
        from ido.core.config import get_settings
        from ido.proof import jobs

        monkeypatch.setattr(jobs, "proof_worker_warning", lambda s: "")
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        monkeypatch.setattr(sys, "argv", ["ido", "check-config"])
        get_settings.cache_clear()
        try:
            main()
        finally:
            get_settings.cache_clear()
        return capsys.readouterr().out

    def test_check_config_shows_worker_state(self, monkeypatch, capsys) -> None:
        import time

        from ido.proof import runtime_status

        _no_docker(monkeypatch)
        conn = _FakeRedis()
        monkeypatch.setattr(runtime_status, "_redis", lambda s: conn)
        env = {
            "IDO_PROOF_ENABLED": "true",
            "IDO_PROOF_SANDBOX": "docker",
            "IDO_PROOF_DOCKER_RUNTIME": "runsc",
        }
        out = self._check_config(monkeypatch, capsys, env)
        assert f"proof.runtime_check   = {stage.NOT_CHECKED}" in out
        assert "WARNING: IDO_PROOF_DOCKER_RUNTIME=runsc: not checked yet" in out
        self._report(conn, "ok", checked_at=time.time())
        out = self._check_config(monkeypatch, capsys, env)
        assert "proof.runtime_check   = ok (checked by the proof worker 0 min ago)" in out
        assert "WARNING: IDO_PROOF_DOCKER_RUNTIME" not in out

    def test_check_config_warns_runtime_ignored(self, monkeypatch, capsys) -> None:
        _no_docker(monkeypatch)
        out = self._check_config(
            monkeypatch,
            capsys,
            {"IDO_PROOF_ENABLED": "true", "IDO_PROOF_DOCKER_RUNTIME": "runsc"},
        )
        assert (
            "WARNING: IDO_PROOF_DOCKER_RUNTIME=runsc is ignored: the proof sandbox is jail" in out
        )

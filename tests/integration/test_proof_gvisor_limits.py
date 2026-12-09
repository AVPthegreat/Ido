"""Real gVisor: the docker backend's process and file-size limits still hold
under --runtime=runsc.

Skipped unless `docker info` lists runsc and the proof image is present
locally (IDO_TEST_PROOF_IMAGE, default ido-proof-python:3.12; never pulled).
What must hold under runsc, as under runc:
- a fork bomb stops at --pids-limit (fork fails, well below the limit + 1);
- a write past --ulimit fsize fails with EFBIG (Python ignores SIGXFSZ).
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from ido.proof.sandbox import SandboxLimits, run_docker

IMAGE = os.environ.get("IDO_TEST_PROOF_IMAGE", "ido-proof-python:3.12")


def _runsc_ready() -> str:
    """'' when the test can run, else why it is skipped."""
    if not shutil.which("docker"):
        return "no docker CLI"
    try:
        info = subprocess.run(
            ["docker", "info", "--format", "{{json .Runtimes}}"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        runtimes = json.loads(info.stdout or "null") if info.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return "docker info did not answer"
    if not isinstance(runtimes, dict) or "runsc" not in runtimes:
        return "runsc (gVisor) is not a docker runtime here"
    image = subprocess.run(
        ["docker", "image", "inspect", IMAGE],
        capture_output=True,
        timeout=15,
        check=False,
    )
    if image.returncode != 0:
        return f"proof image {IMAGE} not present locally (not pulled by tests)"
    return ""


_SKIP = _runsc_ready()
pytestmark = pytest.mark.skipif(bool(_SKIP), reason=_SKIP or "runsc ready")

LIMITS = SandboxLimits(
    timeout_s=30,
    memory_mb=256,
    max_processes=16,  # --pids-limit 64
    file_bytes=1024 * 1024,  # --ulimit fsize=1 MiB
)
PIDS_LIMIT = max(LIMITS.max_processes, 16) * 4

FORK_BOMB = """
import os, time
children = []
result = "no-limit"
for _ in range(1000):
    try:
        pid = os.fork()
    except OSError as exc:
        result = f"fork-failed after {len(children)} errno={exc.errno}"
        break
    if pid == 0:
        time.sleep(30)
        os._exit(0)
    children.append(pid)
for pid in children:
    os.kill(pid, 9)
print(result, flush=True)
"""

BIG_WRITE = """
import errno
try:
    with open("/scratch/big", "wb") as f:
        f.write(b"x" * (4 * 1024 * 1024))
        f.flush()
    print("write-ok")
except OSError as exc:
    print("write-failed", "EFBIG" if exc.errno == errno.EFBIG else exc.errno)
"""


def _run(tmp_path: Path, code: str):
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "t.py").write_text(code, encoding="utf-8")
    return run_docker(
        ["python", "/work/t.py"],
        image=IMAGE,
        repo=repo,
        scratch=tmp_path / "scratch",
        mounts=[],
        env={},
        limits=LIMITS,
        runtime="runsc",
    )


def test_fork_bomb_hits_pids_limit_under_runsc(tmp_path: Path) -> None:
    res = _run(tmp_path, FORK_BOMB)
    assert res.error == "", res.error
    assert "runtime-runsc" in res.isolation
    assert "fork-failed after" in res.output, res.output
    forked = int(res.output.split("fork-failed after ")[1].split()[0])
    assert forked < PIDS_LIMIT


def test_oversized_write_hits_fsize_under_runsc(tmp_path: Path) -> None:
    res = _run(tmp_path, BIG_WRITE)
    assert res.error == "", res.error
    assert "write-failed EFBIG" in res.output, res.output

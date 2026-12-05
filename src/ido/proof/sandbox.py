"""Run one untrusted command in a locked sandbox.

Two backends, both fail closed (no isolation available -> nothing runs):

  jail    (default) an unprivileged local jail, see ido/proof/_jail.py:
          Landlock file-system allowlist (read-only repo copy, one writable
          scratch dir), seccomp with no socket() at all, rlimits, a clean
          environment, its own process group killed at the deadline.
  docker  a throwaway container: --network none, --read-only root,
          all capabilities dropped, no-new-privileges, nobody user, memory /
          CPU / pids limits, repo mounted read-only. Needs a docker CLI the
          worker may use and an image per language (settings).

The command's stdout+stderr go to ONE file in the scratch dir whose size is
capped by RLIMIT_FSIZE (jail) or read back truncated (both), so a test that
prints gigabytes cannot exhaust the worker's memory.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

JAIL_SCRIPT = Path(__file__).with_name("_jail.py")
EXIT_JAIL_FAILED = 125

# read-only system paths a test runner needs (libraries, interpreter, TLS
# config); none of them holds Ido secrets. Missing ones are skipped.
SYSTEM_RO = (
    "/usr",
    "/lib",
    "/lib64",
    "/bin",
    "/sbin",
    "/etc/ld.so.cache",
    "/etc/ld.so.conf",
    "/etc/ld.so.conf.d",
    "/etc/localtime",
    "/etc/ssl",
    "/etc/alternatives",
    "/dev/urandom",
    "/dev/random",
    "/proc/self",  # resolved now: the jail's own /proc/<pid> only
)
SYSTEM_RW = ("/dev/null",)


@dataclass
class SandboxLimits:
    timeout_s: float = 60.0
    memory_mb: int = 1024
    output_bytes: int = 64_000  # what the caller keeps of the combined output
    file_bytes: int = 16 * 1024 * 1024  # largest file the command may write


@dataclass
class SandboxResult:
    backend: str
    returncode: int | None
    output: str  # combined stdout+stderr, capped
    timed_out: bool = False
    duration_s: float = 0.0
    isolation: list[str] = field(default_factory=list)  # layers actually applied
    error: str = ""  # sandbox could not run the command at all

    @property
    def ran(self) -> bool:
        return not self.error


class SandboxUnavailable(Exception):
    pass


def _read_capped(path: Path, limit: int) -> str:
    try:
        with path.open("rb") as fh:
            data = fh.read(limit + 1)
    except OSError:
        return ""
    text = data[:limit].decode("utf-8", errors="replace")
    if len(data) > limit:
        text += "\n[... output truncated ...]"
    return text


def _kill_group(proc: subprocess.Popen) -> None:
    with contextlib.suppress(ProcessLookupError, PermissionError):
        os.killpg(proc.pid, signal.SIGKILL)
    with contextlib.suppress(Exception):
        proc.wait(timeout=5)


def _split_jail_status(text: str) -> tuple[list[str], str, str]:
    """Strip the helper's 'ido-jail:' lines; return (applied, failure, rest)."""
    applied: list[str] = []
    failure = ""
    rest: list[str] = []
    for line in text.splitlines():
        if line.startswith("ido-jail: applied "):
            applied = [p for p in line[len("ido-jail: applied ") :].split(",") if p]
        elif line.startswith("ido-jail: "):
            failure = line[len("ido-jail: ") :]
        else:
            rest.append(line)
    return applied, failure, "\n".join(rest)


def run_jail(
    argv: list[str],
    *,
    cwd: Path,
    ro: list[Path],
    scratch: Path,
    env: dict[str, str],
    limits: SandboxLimits,
    require_landlock: bool = True,
) -> SandboxResult:
    """Run argv inside the local jail. `ro` paths are readable, `scratch` writable."""
    scratch.mkdir(parents=True, exist_ok=True)
    cfg = {
        "ro": [str(p) for p in ro] + [p for p in SYSTEM_RO],
        "rw": [str(scratch)] + list(SYSTEM_RW),
        "cwd": str(cwd),
        "env": env,
        "cpu_seconds": max(1, int(limits.timeout_s) + 1),
        "memory_bytes": limits.memory_mb * 1024 * 1024,
        "fsize_bytes": limits.file_bytes,
        "nofile": 256,
        "nproc_extra": 64,
        "require_landlock": require_landlock,
    }
    # the config lives outside the scratch dir: the test must not read or
    # rewrite it, and it is consumed before the jail closes
    cfg_dir = scratch.parent / f".jailcfg-{uuid.uuid4().hex[:8]}"
    cfg_dir.mkdir()
    cfg_path = cfg_dir / "jail.json"
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    out_path = scratch.parent / f".jailout-{uuid.uuid4().hex[:8]}.txt"
    start = time.monotonic()
    timed_out = False
    try:
        with out_path.open("wb") as out:
            proc = subprocess.Popen(  # noqa: S603 - argv list, no shell
                [sys.executable, "-I", str(JAIL_SCRIPT), str(cfg_path), "--", *argv],
                cwd=str(cwd),
                env={"PATH": "/usr/bin:/bin"},
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
            try:
                proc.wait(timeout=limits.timeout_s)
            except subprocess.TimeoutExpired:
                timed_out = True
            # the whole group goes either way: no orphan survives the run
            _kill_group(proc)
        raw = _read_capped(out_path, limits.output_bytes + 4096)
    finally:
        shutil.rmtree(cfg_dir, ignore_errors=True)
        with contextlib.suppress(OSError):
            out_path.unlink()
    applied, failure, output = _split_jail_status(raw)
    duration = round(time.monotonic() - start, 3)
    if proc.returncode == EXIT_JAIL_FAILED and failure:
        return SandboxResult(
            backend="jail",
            returncode=None,
            output="",
            duration_s=duration,
            error=f"jail could not be set up: {failure}",
        )
    if len(output) > limits.output_bytes:
        output = output[: limits.output_bytes] + "\n[... output truncated ...]"
    return SandboxResult(
        backend="jail",
        returncode=None if timed_out else proc.returncode,
        output=output,
        timed_out=timed_out,
        duration_s=duration,
        isolation=applied,
    )


def run_docker(
    argv: list[str],
    *,
    image: str,
    repo: Path,
    scratch: Path,
    mounts: list[tuple[Path, str]],
    env: dict[str, str],
    limits: SandboxLimits,
    docker_bin: str = "docker",
) -> SandboxResult:
    """Run argv in a throwaway container. `repo` is mounted read-only at /work,
    `scratch` read-write at /scratch, each (host, target) mount read-only."""
    scratch.mkdir(parents=True, exist_ok=True)
    os.chmod(scratch, 0o777)  # the container runs as nobody
    name = f"ido-proof-{uuid.uuid4().hex[:12]}"
    cmd = [
        docker_bin,
        "run",
        "--rm",
        "--name",
        name,
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--user",
        "65534:65534",
        "--pids-limit",
        "128",
        "--memory",
        f"{limits.memory_mb}m",
        "--memory-swap",
        f"{limits.memory_mb}m",
        "--cpus",
        "1",
        "--ulimit",
        f"fsize={limits.file_bytes}",
        "--tmpfs",
        "/tmp:rw,size=64m",
        "-v",
        f"{repo}:/work:ro",
        "-v",
        f"{scratch}:/scratch:rw",
        "-w",
        "/work",
    ]
    for host, target in mounts:
        cmd += ["-v", f"{host}:{target}:ro"]
    for key, value in env.items():
        cmd += ["-e", f"{key}={value}"]
    cmd += [image, *argv]
    out_path = scratch.parent / f".dockerout-{uuid.uuid4().hex[:8]}.txt"
    start = time.monotonic()
    timed_out = False
    try:
        with out_path.open("wb") as out:
            try:
                proc = subprocess.Popen(  # noqa: S603 - argv list, no shell
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
                )
            except FileNotFoundError:
                return SandboxResult(
                    backend="docker", returncode=None, output="", error="docker CLI not found"
                )
            try:
                proc.wait(timeout=limits.timeout_s + 10)  # + container start-up
            except subprocess.TimeoutExpired:
                timed_out = True
                subprocess.run(  # noqa: S603
                    [docker_bin, "kill", name],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=20,
                    check=False,
                )
                _kill_group(proc)
        output = _read_capped(out_path, limits.output_bytes)
    finally:
        with contextlib.suppress(OSError):
            out_path.unlink()
    if proc.returncode == 125 and not timed_out:  # docker itself failed
        return SandboxResult(
            backend="docker",
            returncode=None,
            output="",
            duration_s=round(time.monotonic() - start, 3),
            error=f"docker run failed: {output.strip()[-300:]}",
        )
    return SandboxResult(
        backend="docker",
        returncode=None if timed_out else proc.returncode,
        output=output,
        timed_out=timed_out,
        duration_s=round(time.monotonic() - start, 3),
        isolation=["container", "network-none", "read-only", "cap-drop-all"],
    )


@lru_cache(maxsize=4)
def jail_probe(require_landlock: bool = True) -> str:
    """'' when the local jail works on this host, else why not (cached)."""
    import tempfile

    if not sys.platform.startswith("linux"):
        return "the local jail needs Linux"
    with tempfile.TemporaryDirectory(prefix="ido-jail-probe-") as tmp:
        root = Path(tmp)
        (root / "repo").mkdir()
        res = run_jail(
            ["/bin/true"],
            cwd=root / "repo",
            ro=[root / "repo"],
            scratch=root / "scratch",
            env={"PATH": "/usr/bin:/bin"},
            limits=SandboxLimits(timeout_s=10),
            require_landlock=require_landlock,
        )
    if res.error:
        return res.error
    if res.returncode != 0:
        return f"jail probe exited {res.returncode}: {res.output.strip()[-200:]}"
    return ""

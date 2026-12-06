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
import logging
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

log = logging.getLogger(__name__)

JAIL_SCRIPT = Path(__file__).with_name("_jail.py")
EXIT_JAIL_FAILED = 125
DOCKER_RESULT_NAME = "result.jsonl"  # under /ido-result in the container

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
    disk_mb: int = 64  # everything in the scratch dir together
    max_files: int = 4096  # files + directories in the scratch dir
    max_processes: int = 16  # new processes/threads (RLIMIT_NPROC margin, cgroup pids)
    poll_s: float = 0.02  # how often the scratch quota is checked


@dataclass(frozen=True)
class JailOptions:
    """Host-level jail settings (ido.core.config, IDO_PROOF_*)."""

    require_landlock: bool = True
    min_landlock_abi: int = 6
    uid: int | None = None  # run the test as this uid:gid (worker must be root)
    gid: int | None = None
    cgroup_parent: str = ""  # a delegated cgroup v2 dir: memory.max / pids.max per run


@dataclass
class SandboxResult:
    backend: str
    returncode: int | None
    output: str  # combined stdout+stderr, capped
    timed_out: bool = False
    duration_s: float = 0.0
    isolation: list[str] = field(default_factory=list)  # layers actually applied
    error: str = ""  # sandbox could not run the command at all
    result: str = ""  # what the runner wrote to the Ido-owned result channel
    quota_exceeded: str = ""  # the scratch dir went over the disk / file cap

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


def scratch_over_quota(scratch: Path, max_bytes: int, max_files: int) -> str:
    """'' while the scratch dir is within its caps, else what it exceeded.

    Counts every file at max(size, allocated blocks) and every entry;
    stops walking as soon as a cap is passed, so a flood of files costs the
    worker at most max_files stat calls per check."""
    used = 0
    entries = 0
    for dirpath, dirnames, filenames in os.walk(scratch):
        for name in (*dirnames, *filenames):
            entries += 1
            if entries > max_files:
                return f"more than {max_files} files in the scratch dir"
            with contextlib.suppress(OSError):
                st = os.lstat(os.path.join(dirpath, name))
                # the larger of size and allocated blocks: delayed allocation
                # lags behind writes, sparse files count at full size
                used += max(st.st_size, st.st_blocks * 512)
            if used > max_bytes:
                return f"more than {max_bytes // (1024 * 1024)} MB written to the scratch dir"
    return ""


def _make_cgroup(parent: str, limits: SandboxLimits) -> Path:
    """A leaf cgroup under a delegated parent, with memory and pids caps.
    Raises OSError when the parent cannot host one (caller fails closed)."""
    cg = Path(parent) / f"ido-proof-{uuid.uuid4().hex[:12]}"
    cg.mkdir()
    try:
        (cg / "memory.max").write_text(str(limits.memory_mb * 1024 * 1024), encoding="ascii")
        swap = cg / "memory.swap.max"
        if swap.exists():
            swap.write_text("0", encoding="ascii")
        # cgroup pids counts threads: a Node test runner alone uses about 14
        (cg / "pids.max").write_text(str(max(limits.max_processes, 16) * 4), encoding="ascii")
    except OSError:
        with contextlib.suppress(OSError):
            cg.rmdir()
        raise
    return cg


def _remove_cgroup(cg: Path) -> None:
    with contextlib.suppress(OSError):
        (cg / "cgroup.kill").write_text("1", encoding="ascii")
    for _ in range(50):  # the kernel needs a moment to reap the killed tasks
        try:
            cg.rmdir()
            return
        except OSError:
            time.sleep(0.02)


def run_jail(
    argv: list[str],
    *,
    cwd: Path,
    ro: list[Path],
    scratch: Path,
    env: dict[str, str],
    limits: SandboxLimits,
    require_landlock: bool = True,
    options: JailOptions | None = None,
    result_channel: bool = False,
) -> SandboxResult:
    """Run argv inside the local jail. `ro` paths are readable, `scratch` writable.

    result_channel: open an Ido-owned file OUTSIDE every allowlisted path and
    hand the command only its descriptor (env IDO_PROOF_RESULT_FD); what was
    written there comes back as SandboxResult.result. The jail cannot open
    that file by path, replace it or leave it behind in the scratch dir.
    """
    opts = options or JailOptions(require_landlock=require_landlock)
    scratch.mkdir(parents=True, exist_ok=True)
    if opts.uid is not None:
        # the test runs as another uid: it owns its scratch dir, the parent
        # dir must be traversable (Landlock still limits what it may open)
        try:
            os.chown(scratch, opts.uid, opts.gid if opts.gid is not None else opts.uid)
            scratch.parent.chmod(0o711)
        except OSError as exc:  # not root: the separate uid is impossible, run nothing
            return SandboxResult(
                backend="jail",
                returncode=None,
                output="",
                error=f"jail could not be set up: scratch for uid {opts.uid}: {exc}",
            )
    env = dict(env)
    cfg: dict = {
        "ro": [str(p) for p in ro] + [p for p in SYSTEM_RO],
        "rw": [str(scratch)] + list(SYSTEM_RW),
        "cwd": str(cwd),
        "env": env,
        "cpu_seconds": max(1, int(limits.timeout_s) + 1),
        "memory_bytes": limits.memory_mb * 1024 * 1024,
        "fsize_bytes": min(limits.file_bytes, limits.disk_mb * 1024 * 1024),
        "nofile": 256,
        "nproc_extra": limits.max_processes,
        "require_landlock": opts.require_landlock,
        "min_landlock_abi": opts.min_landlock_abi,
    }
    if opts.uid is not None:
        cfg["uid"] = opts.uid
        cfg["gid"] = opts.gid if opts.gid is not None else opts.uid
    cgroup: Path | None = None
    if opts.cgroup_parent:
        try:
            cgroup = _make_cgroup(opts.cgroup_parent, limits)
        except OSError as exc:
            return SandboxResult(
                backend="jail",
                returncode=None,
                output="",
                error=f"jail could not be set up: cgroup under {opts.cgroup_parent}: {exc}",
            )
        cfg["cgroup"] = str(cgroup)
    # the config lives outside the scratch dir: the test must not read or
    # rewrite it, and it is consumed before the jail closes
    cfg_dir = scratch.parent / f".jailcfg-{uuid.uuid4().hex[:8]}"
    cfg_dir.mkdir()
    cfg_path = cfg_dir / "jail.json"
    out_path = scratch.parent / f".jailout-{uuid.uuid4().hex[:8]}.txt"
    res_path = cfg_dir / "result.jsonl"
    res_fd = -1
    pass_fds: tuple[int, ...] = ()
    if result_channel:
        res_fd = os.open(res_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_CLOEXEC, 0o600)
        env["IDO_PROOF_RESULT_FD"] = str(res_fd)
        cfg["env"] = env
        cfg["keep_fds"] = [res_fd]
        pass_fds = (res_fd,)
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    start = time.monotonic()
    timed_out = False
    quota = ""
    max_disk = limits.disk_mb * 1024 * 1024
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
                pass_fds=pass_fds,
            )
            if res_fd >= 0:
                os.close(res_fd)  # the child holds its own copy
                res_fd = -1
            deadline = start + limits.timeout_s
            while True:
                try:
                    proc.wait(timeout=max(0.0, min(limits.poll_s, deadline - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    pass
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                quota = scratch_over_quota(scratch, max_disk, limits.max_files)
                if quota:
                    break
            # the whole group goes either way: no orphan survives the run
            _kill_group(proc)
            if cgroup is not None:
                _remove_cgroup(cgroup)
                cgroup = None
        if not quota:
            quota = scratch_over_quota(scratch, max_disk, limits.max_files)
        raw = _read_capped(out_path, limits.output_bytes + 4096)
        result_text = _read_capped(res_path, 256_000) if result_channel else ""
    finally:
        if res_fd >= 0:
            os.close(res_fd)
        if cgroup is not None:
            _remove_cgroup(cgroup)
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
    if "rlimits" in applied:
        applied.append(f"scratch-quota-{limits.disk_mb}mb")
    return SandboxResult(
        backend="jail",
        returncode=None if (timed_out or quota) else proc.returncode,
        output=output,
        timed_out=timed_out,
        duration_s=duration,
        isolation=applied,
        result=result_text,
        quota_exceeded=quota,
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
    /scratch is a size-capped tmpfs, each (host, target) mount read-only.

    `scratch` (host) only holds the result channel: a directory mounted at
    /ido-result whose file comes back as SandboxResult.result."""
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
        str(max(limits.max_processes, 16) * 4),
        "--memory",
        f"{limits.memory_mb}m",
        "--memory-swap",
        f"{limits.memory_mb}m",
        "--cpus",
        "1",
        "--ulimit",
        f"fsize={limits.file_bytes}",
        "--tmpfs",
        f"/tmp:rw,size={limits.disk_mb}m",
        "--tmpfs",
        f"/scratch:rw,size={limits.disk_mb}m,uid=65534,gid=65534,mode=0700",
        "-v",
        f"{repo}:/work:ro",
        "-v",
        f"{scratch}:/ido-result:rw",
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
        result_text = _read_capped(scratch / DOCKER_RESULT_NAME, 256_000)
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
        isolation=["container", "network-none", "read-only", "cap-drop-all", "tmpfs-scratch"],
        result=result_text,
    )


@lru_cache(maxsize=8)
def jail_probe(require_landlock: bool = True, options: JailOptions | None = None) -> str:
    """'' when the local jail works on this host, else why not (cached, so a
    failure is logged once per worker process)."""
    import tempfile

    opts = options or JailOptions(require_landlock=require_landlock)
    if not sys.platform.startswith("linux"):
        problem = "the local jail needs Linux"
        log.warning("proof sandbox unavailable: %s", problem)
        return problem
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
            options=opts,
        )
    problem = ""
    if res.error:
        problem = res.error
    elif res.returncode != 0:
        problem = f"jail probe exited {res.returncode}: {res.output.strip()[-200:]}"
    if problem:
        log.warning("proof sandbox unavailable, proofs will be skipped: %s", problem)
    return problem

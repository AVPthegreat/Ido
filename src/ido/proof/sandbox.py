"""Run one untrusted command in a locked sandbox.

Two backends, both fail closed (no isolation available -> nothing runs):

  jail    (default) an unprivileged local jail, see ido/proof/_jail.py:
          Landlock file-system allowlist (read-only repo copy, one writable
          scratch dir), seccomp with no socket() at all, rlimits, a clean
          environment, its own process group killed at the deadline.
  docker  a throwaway container: --network none, --read-only root,
          all capabilities dropped, no-new-privileges, nobody user, memory /
          CPU / pids limits, repo mounted read-only. Needs a docker CLI the
          worker may use and an image per language (settings). With
          IDO_PROOF_DOCKER_RUNTIME=runsc the container runs under gVisor (its
          own user-space kernel); if Docker does not list runsc, nothing runs.

The command's stdout+stderr go to ONE file in the scratch dir whose size is
capped by RLIMIT_FSIZE (jail) or read back truncated (both), so a test that
prints gigabytes cannot exhaust the worker's memory.

Disk (jail): the scratch dir is a size-capped tmpfs when the worker may mount
one (root with CAP_SYS_ADMIN); otherwise a quota poll counts the scratch
dir AND files the jailed processes hold open after deleting them (via
/proc/<pid>/fd), and kills the run past the cap. Between two polls the
hard bound is RLIMIT_FSIZE x RLIMIT_NOFILE x processes (8 MB x 64 x 17,
about 8.5 GB with the defaults) for at most one poll interval; memfd is
blocked by seccomp, so anonymous files do not escape the count.

Result channel (jail): a pipe Ido drains, plus a per-run random nonce sent
through a second pipe that the runner reads and closes before the test is
imported. Records without the nonce are
dropped (see docs/proof.md for what this does and does not stop).
"""

from __future__ import annotations

import contextlib
import json
import logging
import os
import secrets
import select
import shutil
import signal
import stat as stat_mod
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

log = logging.getLogger(__name__)

JAIL_SCRIPT = Path(__file__).with_name("_jail.py")
EXIT_JAIL_FAILED = 125
DOCKER_RESULT_NAME = "result.jsonl"  # under /ido-result in the container
DOCKER_NONCE_NAME = "nonce"  # likewise; the runner deletes it before the test loads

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
    file_bytes: int = 8 * 1024 * 1024  # largest file the command may write (RLIMIT_FSIZE)
    open_files: int = 64  # descriptors per process (RLIMIT_NOFILE)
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
    nonce: str = ""  # records on the result channel must carry it (runners.parse_records)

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


def scratch_over_quota(
    scratch: Path, max_bytes: int, max_files: int, *, extra_bytes: int = 0
) -> str:
    """'' while the scratch dir is within its caps, else what it exceeded.

    Counts every file at max(size, allocated blocks) and every entry;
    stops walking as soon as a cap is passed, so a flood of files costs the
    worker at most max_files stat calls per check. extra_bytes: what the
    run holds outside the tree (open but deleted files, open_deleted_bytes)."""
    used = extra_bytes
    if used > max_bytes:
        return f"more than {max_bytes // (1024 * 1024)} MB written (open, deleted files)"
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


def _group_pids(pgid: int) -> list[int]:
    """Processes in process group pgid (the jail cannot leave its group:
    setsid / setpgid are blocked by seccomp)."""
    out: list[int] = []
    try:
        names = os.listdir("/proc")
    except OSError:
        return out
    for name in names:
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat", "rb") as fh:
                stat = fh.read()
        except OSError:
            continue
        fields = stat[stat.rfind(b")") + 2 :].split()
        if len(fields) > 2 and fields[2] == str(pgid).encode():
            out.append(int(name))
    return out


def open_deleted_bytes(pids: list[int]) -> int:
    """Bytes in regular files these processes hold open after unlinking them:
    they no longer show in the scratch dir but still use its disk."""
    seen: set[tuple[int, int]] = set()
    total = 0
    for pid in pids:
        fd_dir = f"/proc/{pid}/fd"
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        for fd in fds:
            path = f"{fd_dir}/{fd}"
            try:
                if not os.readlink(path).endswith(" (deleted)"):
                    continue
                st = os.stat(path)
            except OSError:
                continue
            key = (st.st_dev, st.st_ino)
            if key in seen or not stat_mod.S_ISREG(st.st_mode):
                continue
            seen.add(key)
            total += max(st.st_size, st.st_blocks * 512)
    return total


_MS_NOSUID = 0x2
_MS_NODEV = 0x4
_MNT_DETACH = 0x2


def _mount_tmpfs(path: Path, size_mb: int, uid: int, gid: int) -> str:
    """Mount a size-capped tmpfs on path; '' on success, else why not.
    Needs CAP_SYS_ADMIN (root in a normal container lacks it: then the
    quota poll and rlimits are the cap)."""
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    opts = f"size={size_mb}m,nr_inodes=8192,mode=0700,uid={uid},gid={gid}".encode()
    rc = libc.mount(b"tmpfs", str(path).encode(), b"tmpfs", _MS_NOSUID | _MS_NODEV, opts)
    if rc != 0:
        return os.strerror(ctypes.get_errno())
    return ""


def _umount(path: Path) -> None:
    import ctypes

    libc = ctypes.CDLL(None, use_errno=True)
    libc.umount2(str(path).encode(), _MNT_DETACH)


class _PipeReader:
    """Drain the result pipe in a thread (a writer must never block on a full
    pipe), keeping at most `cap` bytes."""

    def __init__(self, fd: int, cap: int) -> None:
        self.fd = fd
        self.cap = cap
        self.chunks: list[bytes] = []
        self.kept = 0
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self._run, name="ido-proof-result", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        while True:
            ready, _, _ = select.select([self.fd], [], [], 0.1)
            if not ready:
                if self.stop.is_set():
                    return
                continue
            try:
                chunk = os.read(self.fd, 65536)
            except OSError:
                return
            if not chunk:
                return
            if self.kept < self.cap:
                keep = chunk[: self.cap - self.kept]
                self.chunks.append(keep)
                self.kept += len(keep)

    def text(self) -> str:
        self.stop.set()
        self.thread.join(timeout=5)
        return b"".join(self.chunks).decode("utf-8", errors="replace")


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

    result_channel: hand the command the write end of a pipe Ido drains (env
    IDO_PROOF_RESULT_FD) and the read end of a second pipe holding a random
    per-run nonce (env IDO_PROOF_NONCE_FD). What was written comes back as
    SandboxResult.result, the nonce as SandboxResult.nonce. Nothing in the
    scratch dir is read as a result. The runner reads the nonce and closes
    that pipe before the test is imported; records without it are dropped
    (runners.parse_records), which is what stops a process that reopens the
    result pipe through /proc/<runner pid>/fd.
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
        "nofile": limits.open_files,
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
    child_fds: list[int] = []  # our copies of the descriptors the jail gets
    reader: _PipeReader | None = None
    nonce = ""
    if result_channel:
        # a pipe, so the node runner can reopen it close-on-exec through
        # /proc/self/fd (Landlock refuses that for a file) and close the
        # inherited descriptor before any test process is spawned
        res_read, res_write = os.pipe()
        reader = _PipeReader(res_read, 256_000)
        nonce_read, nonce_write = os.pipe()
        nonce = secrets.token_hex(16)
        os.write(nonce_write, nonce.encode("ascii"))
        os.close(nonce_write)
        child_fds = [res_write, nonce_read]
        env["IDO_PROOF_RESULT_FD"] = str(res_write)
        env["IDO_PROOF_NONCE_FD"] = str(nonce_read)
        cfg["env"] = env
        cfg["keep_fds"] = list(child_fds)
    isolation_extra: list[str] = []
    tmpfs = False
    start = time.monotonic()
    timed_out = False
    quota = ""
    max_disk = limits.disk_mb * 1024 * 1024
    try:
        cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
        if os.geteuid() == 0:  # a hard cap when the worker may mount (CAP_SYS_ADMIN)
            owner = opts.uid if opts.uid is not None else 0
            group = opts.gid if opts.gid is not None else owner
            if not _mount_tmpfs(scratch, limits.disk_mb, owner, group):
                tmpfs = True
                isolation_extra.append(f"tmpfs-scratch-{limits.disk_mb}mb")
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
                pass_fds=tuple(child_fds),
            )
            for fd in child_fds:  # the child holds its own copies
                os.close(fd)
            child_fds = []
            deadline = start + limits.timeout_s
            polls = 0
            while True:
                try:
                    proc.wait(timeout=max(0.0, min(limits.poll_s, deadline - time.monotonic())))
                    break
                except subprocess.TimeoutExpired:
                    pass
                if time.monotonic() >= deadline:
                    timed_out = True
                    break
                polls += 1
                # open-but-deleted files every ~5 polls: a /proc scan per poll is costly
                hidden = open_deleted_bytes(_group_pids(proc.pid)) if polls % 5 == 0 else 0
                quota = scratch_over_quota(scratch, max_disk, limits.max_files, extra_bytes=hidden)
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
        result_text = reader.text() if reader is not None else ""
    finally:
        for fd in child_fds:
            os.close(fd)
        if reader is not None:
            reader.text()  # stops the thread (no-op when it already ended)
            os.close(reader.fd)
        if tmpfs:
            _umount(scratch)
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
        applied += isolation_extra
    return SandboxResult(
        backend="jail",
        returncode=None if (timed_out or quota) else proc.returncode,
        output=output,
        timed_out=timed_out,
        duration_s=duration,
        isolation=applied,
        result=result_text,
        quota_exceeded=quota,
        nonce=nonce,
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
    runtime: str = "",
) -> SandboxResult:
    """Run argv in a throwaway container. `repo` is mounted read-only at /work,
    /scratch is a size-capped tmpfs, each (host, target) mount read-only.

    `scratch` (host) only holds the result channel: a directory mounted at
    /ido-result whose file comes back as SandboxResult.result.

    runtime: the OCI runtime (`--runtime=<value>`, e.g. runsc for gVisor);
    "" leaves Docker's default. Docker refuses an unknown runtime (exit 125),
    which comes back as an error: the command never runs under another one."""
    scratch.mkdir(parents=True, exist_ok=True)
    os.chmod(scratch, 0o777)  # the container runs as nobody
    # the runner reads the nonce and deletes the file before the test loads
    nonce = secrets.token_hex(16)
    nonce_file = scratch / DOCKER_NONCE_NAME
    nonce_file.write_text(nonce, encoding="ascii")
    nonce_file.chmod(0o644)
    env = {**env, "IDO_PROOF_NONCE_PATH": f"/ido-result/{DOCKER_NONCE_NAME}"}
    name = f"ido-proof-{uuid.uuid4().hex[:12]}"
    cmd = [
        docker_bin,
        "run",
        "--rm",
        *([f"--runtime={runtime}"] if runtime else []),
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
        isolation=[
            "container",
            *([f"runtime-{runtime}"] if runtime else []),
            "network-none",
            "read-only",
            "cap-drop-all",
            "tmpfs-scratch",
        ],
        result=result_text,
        nonce=nonce,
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


_RUNTIME_CHECK_TTL_S = 60.0
_runtime_checks: dict[tuple[str, str], tuple[float, str, str]] = {}

# what a runtime check found (stored in Redis by the proof worker, shown by
# /readyz and `ido check-config`; never with Docker's own error text)
RUNTIME_OK = "ok"
RUNTIME_MISSING = "missing"
RUNTIME_CANNOT_CHECK = "cannot-check"


def docker_runtimes(docker_bin: str = "docker") -> set[str]:
    """Runtime names `docker info` lists. Raises RuntimeError when the docker
    CLI or daemon cannot answer."""
    try:
        proc = subprocess.run(  # noqa: S603 - argv list, no shell
            [docker_bin, "info", "--format", "{{json .Runtimes}}"],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        )
    except FileNotFoundError:
        raise RuntimeError(f"docker CLI not found ({docker_bin})") from None
    except subprocess.TimeoutExpired:
        raise RuntimeError("docker info did not answer within 15 s") from None
    if proc.returncode != 0:
        raise RuntimeError(f"docker info failed: {proc.stderr.strip()[-200:]}")
    try:
        runtimes = json.loads(proc.stdout or "null")
    except json.JSONDecodeError:
        raise RuntimeError("docker info returned no runtime list") from None
    if not isinstance(runtimes, dict):
        raise RuntimeError("docker info returned no runtime list")
    return set(runtimes)


def docker_runtime_check(runtime: str, docker_bin: str = "docker") -> tuple[str, str]:
    """(state, problem) for running containers under `runtime` ("" = Docker's
    default): state is RUNTIME_OK (problem ''), RUNTIME_MISSING or
    RUNTIME_CANNOT_CHECK. Fail closed: a runtime Docker does not list means
    no proof runs, never a fallback to runc. Answers are kept 60 s (one call
    per proof job and per worker maintenance), and a problem is logged once
    per change."""
    if not runtime:
        return RUNTIME_OK, ""
    key = (docker_bin, runtime)
    now = time.monotonic()
    cached = _runtime_checks.get(key)
    if cached is not None and now - cached[0] < _RUNTIME_CHECK_TTL_S:
        return cached[1], cached[2]
    try:
        listed = docker_runtimes(docker_bin)
    except RuntimeError as exc:
        state = RUNTIME_CANNOT_CHECK
        problem = f"cannot check for docker runtime {runtime!r}: {exc}"
    else:
        if runtime in listed:
            state, problem = RUNTIME_OK, ""
        else:
            state = RUNTIME_MISSING
            problem = (
                f"docker runtime {runtime!r} is not installed (docker info lists "
                f"{', '.join(sorted(listed)) or 'none'}); see docs/DEPLOY.md, gVisor"
            )
    if problem and (cached is None or cached[2] != problem):
        log.warning("proof sandbox unavailable, proofs will be skipped: %s", problem)
    _runtime_checks[key] = (now, state, problem)
    return state, problem


def docker_runtime_problem(runtime: str, docker_bin: str = "docker") -> str:
    """'' when Docker can run containers under `runtime`, else why not (see
    docker_runtime_check)."""
    return docker_runtime_check(runtime, docker_bin)[1]

"""Minimal sandbox for running a repository's tests and a generated regression test.

Model-generated test code is untrusted (the error message it was written from
can carry user input, so a prompt injection is possible). Every run gets:

  - a fresh temp directory holding only the repository at one commit
    (extracted from GitHub's tarball: regular files only, no links, no
    absolute or `..` paths, size and file-count caps)
  - an EMPTY environment except PATH, HOME (inside the temp dir), LANG and
    PYTHONPATH: no IDO_* settings, no tokens, no keys
  - rlimits: CPU seconds, address space, max file size, no core dumps
  - a wall-clock timeout that kills the whole process group
  - network: a kernel network namespace via `unshare -rn` (also a new PID
    namespace with its own /proc, so the worker's environment is not
    visible) when the host allows unprivileged user namespaces. When it does
    not, IDO_PRODFIX_SANDBOX_REQUIRE_NETNS=true (the default) REFUSES to run:
    no proof, so no auto-merge, but the PR is still opened for a human. With
    it set to false, the run falls back to "process" isolation: a Python
    socket guard (sitecustomize) that blocks inet connections, plus the
    worker marking itself non-dumpable so its /proc environ is unreadable.
    That fallback is best effort (native code can bypass it, and files the
    worker user can read stay readable); use it on demo hosts only.

When the proof job's container sandbox (demo-day P0-1) lands on main, this
module is the one place to swap.
"""

from __future__ import annotations

import io
import logging
import os
import resource
import shutil
import signal
import subprocess
import sys
import tarfile
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath

logger = logging.getLogger("ido.prodfix.sandbox")

MAX_FILES = 20_000
MAX_EXTRACTED_BYTES = 300 * 1024 * 1024
OUTPUT_CAP = 20_000

_SOCKET_GUARD = '''\
"""Ido sandbox: block network connections from Python (best effort)."""
import socket as _s

_orig_connect = _s.socket.connect
_orig_connect_ex = _s.socket.connect_ex


def _blocked(self, *a, **k):
    if self.family == getattr(_s, "AF_UNIX", None):
        return _orig_connect(self, *a, **k)
    raise OSError(101, "network disabled in the Ido sandbox")


def _blocked_ex(self, *a, **k):
    if self.family == getattr(_s, "AF_UNIX", None):
        return _orig_connect_ex(self, *a, **k)
    return 101


_s.socket.connect = _blocked
_s.socket.connect_ex = _blocked_ex
'''


class SandboxUnavailable(RuntimeError):
    """The required isolation is not available on this host."""


@dataclass(frozen=True)
class RunResult:
    returncode: int
    output: str
    timed_out: bool
    isolation: str  # netns | process

    @property
    def passed(self) -> bool:
        return self.returncode == 0 and not self.timed_out


def safe_extract(data: bytes, dest: Path) -> None:
    """Extract a GitHub tarball (one top-level dir) into dest, stripping that dir.

    Only regular files and directories; anything else (symlinks, hard links,
    devices) is skipped. Absolute paths and `..` raise ValueError.
    """
    total = 0
    count = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
        for member in tar:
            parts = PurePosixPath(member.name).parts
            if len(parts) <= 1:
                continue  # the top-level directory itself (or a pax header)
            rel = PurePosixPath(*parts[1:])
            if rel.is_absolute() or ".." in rel.parts or member.name.startswith("/"):
                raise ValueError(f"unsafe path in tarball: {member.name!r}")
            target = dest / rel
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                continue
            count += 1
            total += member.size
            if count > MAX_FILES or total > MAX_EXTRACTED_BYTES:
                raise ValueError("repository too large for the sandbox")
            src = tar.extractfile(member)
            if src is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            if member.mode & 0o111:
                target.chmod(0o755)


@lru_cache(maxsize=1)
def netns_available() -> bool:
    """True when `unshare -rn` (unprivileged user + network namespace) works here."""
    exe = shutil.which("unshare")
    if exe is None:
        return False
    try:
        run = subprocess.run(
            [exe, "-rn", "--pid", "--fork", "--mount-proc", "true"],
            capture_output=True,
            timeout=10,
            env={"PATH": os.environ.get("PATH", "/usr/bin:/bin")},
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return run.returncode == 0


def _make_non_dumpable() -> None:
    """Hide this (worker) process's /proc/<pid>/environ from same-uid children."""
    try:
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        libc.prctl(4, 0, 0, 0, 0)  # PR_SET_DUMPABLE = 4
    except Exception:  # noqa: BLE001 - not Linux / no libc: nothing more to do
        logger.debug("prctl(PR_SET_DUMPABLE) unavailable")


def _limits(cpu_seconds: int, memory_mb: int) -> Callable[[], None]:
    def apply() -> None:
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_seconds, cpu_seconds))
        mem = memory_mb * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (mem, mem))
        resource.setrlimit(resource.RLIMIT_FSIZE, (64 * 1024 * 1024, 64 * 1024 * 1024))
        resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    return apply


def run_sandboxed(
    argv: list[str],
    cwd: Path,
    *,
    timeout: int,
    memory_mb: int,
    require_netns: bool,
) -> RunResult:
    """Run argv in cwd under the sandbox. Raises SandboxUnavailable (fail closed)."""
    if not argv:
        raise ValueError("empty command")
    # "python" means the worker's interpreter (it has pytest); never a PATH lookup
    argv = [
        sys.executable if a in ("python", "python3") and i == 0 else a for i, a in enumerate(argv)
    ]
    use_netns = netns_available()
    if not use_netns and require_netns:
        raise SandboxUnavailable(
            "no network namespace on this host (IDO_PRODFIX_SANDBOX_REQUIRE_NETNS=true)"
        )
    home = cwd / ".ido-sandbox-home"
    guard_dir = cwd / ".ido-sandbox-site"
    home.mkdir(exist_ok=True)
    guard_dir.mkdir(exist_ok=True)
    (guard_dir / "sitecustomize.py").write_text(_SOCKET_GUARD, encoding="utf-8")
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(home),
        "LANG": "C.UTF-8",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": f"{guard_dir}{os.pathsep}{cwd}",
        "NO_PROXY": "*",
        "http_proxy": "http://127.0.0.1:9",
        "https_proxy": "http://127.0.0.1:9",
    }
    if use_netns:
        unshare = shutil.which("unshare") or "unshare"
        argv = [unshare, "-rn", "--pid", "--fork", "--mount-proc", *argv]
    else:
        _make_non_dumpable()
    isolation = "netns" if use_netns else "process"
    proc = subprocess.Popen(  # noqa: S603 - argv list, no shell, scrubbed env
        argv,
        cwd=cwd,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
        preexec_fn=_limits(timeout, memory_mb),  # noqa: PLW1509 - rlimits need it
    )
    try:
        out, _ = proc.communicate(timeout=timeout)
        timed_out = False
    except subprocess.TimeoutExpired:
        with suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        out, _ = proc.communicate()
        timed_out = True
    # the CPU rlimit (= the timeout) may fire just before the wall clock does
    if proc.returncode in (-signal.SIGKILL, -signal.SIGXCPU):
        timed_out = True
    text = (out or b"").decode("utf-8", errors="replace")
    if len(text) > OUTPUT_CAP:
        text = text[:2000] + "\n...[truncated]...\n" + text[-(OUTPUT_CAP - 2100) :]
    return RunResult(
        returncode=proc.returncode if proc.returncode is not None else -1,
        output=text,
        timed_out=timed_out,
        isolation=isolation,
    )

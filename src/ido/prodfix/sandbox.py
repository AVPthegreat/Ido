"""Run a regression test or a repository's tests in the shared jail, fail closed.

Model-generated test code is untrusted (the error message it was written
from can carry user input, so a prompt injection is possible), and so is
the repository's own test code. Every prodfix execution goes through the
SAME locked jail as proof-carrying findings (ido.proof.sandbox.run_jail,
ido/proof/_jail.py); there is no second, weaker sandbox. It does not need
user or network namespaces (many hosts, this one included, forbid them):

  - Landlock (ABI >= IDO_PROOF_MIN_LANDLOCK_ABI, default 6): the repository
    copy, the interpreter and system libraries are READ-ONLY; one fresh
    scratch directory (HOME / TMPDIR) is the only writable place. /proc is
    limited to the jail's own /proc/self, so the worker's
    /proc/<pid>/environ (API keys, tokens) cannot be opened, and neither can
    .env files or keys anywhere on the host.
  - seccomp: socket(2) fails for every address family, so no network for
    Python, node, native code, subprocesses or ctypes alike; ptrace,
    process_vm_*, setsid, setpgid, kill(-1 / -pgid), new user namespaces
    and file-metadata changes fail too.
  - rlimits: CPU seconds, address space, file size, open files, no core
    dumps, and RLIMIT_NPROC (what the uid already runs + a small margin:
    a fork bomb stops there); optional cgroup v2 leaf (memory.max,
    pids.max) when IDO_PROOF_CGROUP_PARENT is set.
  - a scrubbed environment: PATH, HOME/TMPDIR (the scratch dir), LANG,
    PYTHONPATH (the repository), PYTHONDONTWRITEBYTECODE. No IDO_* setting,
    token or key is passed.
  - the test runs in its own session; setsid/setpgid are denied, so it
    cannot leave the process group, and at the deadline the whole group is
    killed (and the cgroup, when configured). A CPU-rlimit kill counts as
    a timeout too.

Fail closed: when the jail cannot be set up on this host (no Landlock, an
ABI below the minimum, not Linux), SandboxUnavailable is raised and NOTHING
runs: no proof, so no auto-merge, but the PR is still opened for a human.
Landlock is always required here, whatever IDO_PROOF_REQUIRE_LANDLOCK says.
"""

from __future__ import annotations

import io
import logging
import shutil
import signal
import sys
import tarfile
import uuid
from dataclasses import dataclass
from pathlib import Path

from ido.fixes.paths import repo_path_problem
from ido.proof.runners import (
    RunRecord,
    _venv_paths,
    install_support,
    node_spec,
    parse_records,
    python_spec,
)
from ido.proof.sandbox import JailOptions, SandboxLimits, jail_probe, run_jail

logger = logging.getLogger("ido.prodfix.sandbox")

MAX_FILES = 20_000
MAX_EXTRACTED_BYTES = 300 * 1024 * 1024
OUTPUT_CAP = 20_000
# directories an executable outside the repo may come from (all read-only in the jail)
_SYSTEM_BIN_ROOTS = (Path("/usr"), Path("/bin"))
# argv[0] of the regression run: [REGRESSION_PROGRAM, <test path>]. Not a
# program on disk: run_sandboxed runs the test through Ido's own runner
# (ido/proof/support: pytest wrapper / node reporter) with the result
# channel on, so the run comes back with structured records (exception
# type, module, stack files), the same ones proof-carrying findings use.
REGRESSION_PROGRAM = "ido-regression-run"


class SandboxUnavailable(RuntimeError):
    """The jail cannot run on this host (fail closed: nothing was executed)."""


@dataclass(frozen=True)
class RunResult:
    returncode: int
    output: str
    timed_out: bool
    isolation: str  # the jail layers actually applied, comma-separated
    # the regression run's records (Ido's runner, nonce-checked); empty for
    # any other command and when the runner wrote nothing
    records: tuple[RunRecord, ...] = ()
    # the records were filtered by this run's random nonce (only the
    # regression run with a working result channel)
    nonce_checked: bool = False

    @property
    def passed(self) -> bool:
        return self.returncode == 0 and not self.timed_out


@dataclass(frozen=True)
class SandboxConfig:
    timeout_s: float = 120.0
    memory_mb: int = 1024
    disk_mb: int = 64
    max_processes: int = 16
    min_landlock_abi: int = 6
    cgroup_parent: str = ""
    uid: int | None = None
    gid: int | None = None
    python: str = ""  # interpreter with pytest; empty = the worker's own
    node: str = "node"

    @classmethod
    def from_settings(cls, s: object) -> SandboxConfig:
        g = getattr  # Settings, kept loose so tests can pass a namespace
        return cls(
            timeout_s=max(5.0, float(g(s, "prodfix_sandbox_timeout_seconds", 120))),
            memory_mb=max(128, int(g(s, "prodfix_sandbox_memory_mb", 1024))),
            disk_mb=max(4, int(g(s, "proof_disk_mb", 64))),
            max_processes=max(4, int(g(s, "proof_max_processes", 16))),
            min_landlock_abi=max(1, int(g(s, "proof_min_landlock_abi", 6))),
            cgroup_parent=str(g(s, "proof_cgroup_parent", "") or "").strip(),
            uid=g(s, "proof_jail_uid", None),
            gid=g(s, "proof_jail_gid", None),
            python=str(g(s, "proof_python", "") or ""),
            node=str(g(s, "proof_node", "node") or "node"),
        )

    def jail_options(self) -> JailOptions:
        # Landlock is not optional for prodfix: without it the jail could
        # read the worker's /proc environ and every file the uid can read
        return JailOptions(
            require_landlock=True,
            min_landlock_abi=self.min_landlock_abi,
            uid=self.uid,
            gid=self.gid,
            cgroup_parent=self.cgroup_parent,
        )

    def limits(self) -> SandboxLimits:
        return SandboxLimits(
            timeout_s=self.timeout_s,
            memory_mb=self.memory_mb,
            output_bytes=OUTPUT_CAP,
            disk_mb=self.disk_mb,
            max_processes=self.max_processes,
        )


def safe_extract(data: bytes, dest: Path) -> None:
    """Extract a GitHub tarball (one top-level dir) into dest, stripping that dir.

    Only regular files and directories; anything else (symlinks, hard links,
    devices) is skipped. Unsafe paths (absolute, '..', .git) raise ValueError.
    """
    total = 0
    count = 0
    base = dest.resolve()
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:*") as tar:
        for member in tar:
            parts = member.name.split("/", 1)
            if len(parts) < 2 or not parts[1].strip("/"):
                continue  # the top-level directory itself (or a pax header)
            rel = parts[1].rstrip("/")
            if member.name.startswith("/") or ".." in rel.split("/"):
                raise ValueError(f"unsafe path in tarball: {member.name!r}")
            if not (member.isdir() or member.isfile()):
                continue
            if repo_path_problem(rel) is not None:
                continue  # odd names (spaces, .git, ...) are not needed to run tests
            target = base / rel
            if not target.resolve().is_relative_to(base):
                raise ValueError(f"unsafe path in tarball: {member.name!r}")
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            count += 1
            total += member.size
            if count > MAX_FILES or total > MAX_EXTRACTED_BYTES:
                raise ValueError("repository too large for the sandbox")
            src = tar.extractfile(member)
            if src is None:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            with src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
            if member.mode & 0o111:
                target.chmod(0o755)


def sandbox_problem(cfg: SandboxConfig) -> str:
    """'' when the jail works on this host, else why not (cached per options)."""
    return jail_probe(True, cfg.jail_options())


def _resolve_argv(argv: list[str], cfg: SandboxConfig) -> tuple[list[str], list[Path]]:
    """Absolute argv[0] (the jail execs it directly) + the extra read-only
    paths it needs. Raises ValueError for a program the jail must not run."""
    prog = argv[0]
    if prog in ("python", "python3"):
        python = cfg.python or sys.executable
        exe = shutil.which(python) or python
        return [exe, *argv[1:]], [Path(p) for p in _venv_paths(exe)]
    if prog == "pytest":  # the console script would need its venv's bin dir on PATH
        python = cfg.python or sys.executable
        exe = shutil.which(python) or python
        return [exe, "-m", "pytest", *argv[1:]], [Path(p) for p in _venv_paths(exe)]
    if prog == "node":
        exe = shutil.which(cfg.node) or cfg.node
        return [exe, *argv[1:]], [Path(exe).resolve().parent.parent]
    found = shutil.which(prog, path="/usr/local/bin:/usr/bin:/bin")
    if found is None:
        raise ValueError(f"{prog!r} is not an allowed test program")
    real = Path(found).resolve()
    if not any(real.is_relative_to(r) for r in _SYSTEM_BIN_ROOTS):
        raise ValueError(f"{prog!r} resolves outside the system directories")
    return [str(real), *argv[1:]], []


def _regression_spec(
    test_path: str, repo: Path, scratch: Path, cfg: SandboxConfig
) -> tuple[list[str], dict[str, str], list[Path]]:
    """(argv, env, extra read-only paths) to run one regression test file
    through Ido's runner. The support files go next to the copy, never in it."""
    support = repo.parent / f"support-{uuid.uuid4().hex[:8]}"
    install_support(support)
    if test_path.endswith(".py"):
        python = cfg.python or sys.executable
        exe = shutil.which(python) or python
        spec = python_spec(
            python=exe,
            repo=str(repo),
            filename=test_path,
            scratch=str(scratch),
            support=str(support),
            src_dir=(repo / "src").is_dir(),
        )
    elif test_path.endswith((".js", ".mjs", ".cjs")):
        exe = shutil.which(cfg.node) or cfg.node
        spec = node_spec(
            node=exe,
            language="javascript",
            filename=test_path,
            scratch=str(scratch),
            support=str(support),
        )
    else:
        raise ValueError(f"no runner for {test_path!r}")
    return spec.argv, spec.env, [support, *spec.ro]


def run_sandboxed(argv: list[str], repo: Path, *, cfg: SandboxConfig) -> RunResult:
    """Run argv with cwd = repo (read-only) inside the jail.

    A fresh scratch dir is created NEXT TO repo for this one run (the caller
    gives every run its own parent directory). Raises SandboxUnavailable
    when the jail is not available (fail closed) and ValueError for an
    unknown program."""
    if not argv:
        raise ValueError("empty command")
    problem = sandbox_problem(cfg)
    if problem:
        raise SandboxUnavailable(f"the sandbox jail is unavailable: {problem}")
    regression = argv[0] == REGRESSION_PROGRAM
    if regression and len(argv) != 2:
        raise ValueError("the regression run takes exactly one test path")
    if not regression:
        full_argv, extra_ro = _resolve_argv(argv, cfg)
    scratch = repo.parent / f"scratch-{uuid.uuid4().hex[:8]}"
    scratch.mkdir()
    if regression:
        full_argv, env, extra_ro = _regression_spec(argv[1], repo, scratch, cfg)
    else:
        env = _plain_env(repo, scratch)
    res = run_jail(
        full_argv,
        cwd=repo,
        ro=[repo, *extra_ro],
        scratch=scratch,
        env=env,
        limits=cfg.limits(),
        options=cfg.jail_options(),
        result_channel=regression,
    )
    if not res.ran:
        raise SandboxUnavailable(res.error)
    timed_out = res.timed_out
    rc = res.returncode
    # the CPU rlimit (= the timeout) may fire just before the wall clock does
    if rc in (-signal.SIGKILL, -signal.SIGXCPU):
        timed_out = True
    text = res.output
    if res.quota_exceeded:
        text += f"\n[sandbox: {res.quota_exceeded}]"
    if len(text) > OUTPUT_CAP:
        text = text[:2000] + "\n...[truncated]...\n" + text[-(OUTPUT_CAP - 2100) :]
    records = tuple(parse_records(res.result, nonce=res.nonce)) if regression else ()
    return RunResult(
        returncode=rc if rc is not None else -1,
        output=text,
        timed_out=timed_out,
        isolation=",".join(res.isolation) or "jail",
        records=records,
        nonce_checked=regression and bool(res.nonce),
    )


def _plain_env(repo: Path, scratch: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": str(scratch),
        "TMPDIR": str(scratch),
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "CI": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(repo),
        "PYTEST_ADDOPTS": "-p no:cacheprovider",
    }

"""The proof stage: turn serious findings into proven ones, or leave them be.

Runs AFTER the review comment is posted, as its own queued job
(ido.proof.jobs), so a proof never delays or removes a finding; in a review
that posts nothing (review-local, the bench) it runs straight after the
findings are stored. For each posted finding of severity high or critical,
up to the per-review caps (attempts, model dollars, the job's time budget;
the budget counts the download, the index build, each model call at its
timeout and both sandbox runs, and when it cannot fit the next finding the
stage stops and leaves that finding and every later one untouched):

  1. download the repository at the PR head once, into a temp dir, read-only,
     and index its Python tree once (HeadIndex, cached by head sha, tree
     path and a fingerprint of the tree's content);
  2. ask the ProofAgent for one small test (pytest / node:test);
  3. run that test in the sandbox (ido.proof.sandbox) against the head copy;
  4. FAILS with the bug's exception -> status "proven": the comment carries
     the test and the one-line command; anything else -> the finding is
     posted exactly as before (a failed proof never drops a finding).

Everything is recorded: the finding row (proof_status, proof), a `proof`
gate check, a `finding_proof` audit event per finding and one
`proof_stage_completed` event per review.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import re
import shutil
import stat
import sys
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import Settings, get_settings
from ido.db.models import CheckResult, Finding, GateCheck
from ido.llm.budget import BudgetExceeded
from ido.llm.client import LLMClient, LLMError
from ido.llm.router import PROOF_MODEL_CALLS
from ido.proof.agent import FindingBrief, check_draft, write_proof
from ido.proof.runners import (
    DEFAULT_POSTED_IMAGE_NODE,
    DEFAULT_POSTED_IMAGE_PYTHON,
    RunRecord,
    RunSpec,
    Verdict,
    classify,
    has_frame_in,
    install_support,
    language_for,
    node_spec,
    parse_records,
    posted_command,
    posted_command_blockers,
    proof_filename,
    python_spec,
)
from ido.proof.sandbox import (
    DOCKER_RESULT_NAME,
    RUNTIME_CANNOT_CHECK,
    RUNTIME_MISSING,
    RUNTIME_OK,
    JailOptions,
    SandboxLimits,
    SandboxResult,
    docker_runtime_check,
    jail_probe,
    run_docker,
    run_jail,
)
from ido.proof.snapshot import SnapshotError, fetch_snapshot, make_read_only, remove_tree
from ido.proof.vet import _PY_MAX_SOURCE_BYTES, RepoIndex, vet_test_code
from ido.repo_config import RepoConfig
from ido.static_analysis.workspace import safe_relative
from ido.verify.gate import GatedFinding

ACTOR = "ido-worker"
SERIOUS = frozenset({"critical", "high"})
STATUSES = ("proven", "not_proven", "error", "skipped")
BUDGET_MARGIN_S = 15.0  # writing the test, recording, editing the comment
_SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "dist", "build"}


@dataclass
class ProofConfig:
    sandbox: str = "jail"
    require_landlock: bool = True
    min_landlock_abi: int = 6
    timeout_s: float = 60.0
    # worst case of one ProofAgent call: PROOF_MODEL_CALLS x IDO_LLM_TIMEOUT
    # (the proof client never retries and has no fallback, ido.llm.router)
    model_timeout_s: float = 180.0
    memory_mb: int = 1024
    disk_mb: int = 64
    max_processes: int = 16
    cgroup_parent: str = ""
    jail_uid: int | None = None
    jail_gid: int | None = None
    output_bytes: int = 8000
    max_attempts: int = 3
    max_usd: float = 0.10
    snapshot_max_mb: int = 50
    python: str = ""
    node: str = "node"
    docker_bin: str = "docker"
    docker_runtime: str = ""  # "" = Docker's default (runc), runsc = gVisor
    docker_image_python: str = ""
    docker_image_node: str = ""
    posted_image_python: str = DEFAULT_POSTED_IMAGE_PYTHON
    posted_image_node: str = DEFAULT_POSTED_IMAGE_NODE

    @classmethod
    def from_settings(cls, s: Settings) -> ProofConfig:
        return cls(
            sandbox=s.proof_sandbox.strip().lower() or "jail",
            require_landlock=s.proof_require_landlock,
            min_landlock_abi=max(1, int(s.proof_min_landlock_abi)),
            timeout_s=max(5.0, float(s.proof_timeout_seconds)),
            model_timeout_s=PROOF_MODEL_CALLS * max(1.0, float(s.llm_timeout)),
            memory_mb=max(128, int(s.proof_memory_mb)),
            disk_mb=max(4, int(s.proof_disk_mb)),
            max_processes=max(4, int(s.proof_max_processes)),
            cgroup_parent=s.proof_cgroup_parent.strip(),
            jail_uid=s.proof_jail_uid,
            jail_gid=s.proof_jail_gid,
            output_bytes=max(1000, int(s.proof_output_bytes)),
            max_attempts=max(0, int(s.proof_max_attempts)),
            max_usd=max(0.0, float(s.proof_max_usd_per_review)),
            snapshot_max_mb=max(1, int(s.proof_snapshot_max_mb)),
            python=s.proof_python,
            node=s.proof_node or "node",
            docker_bin=s.proof_docker_bin or "docker",
            docker_runtime=s.proof_docker_runtime.strip(),
            docker_image_python=s.proof_docker_image_python,
            docker_image_node=s.proof_docker_image_node,
            posted_image_python=s.proof_posted_image_python,
            posted_image_node=s.proof_posted_image_node,
        )

    def runs_need_s(self) -> float:
        """Worst case of the two sandbox runs of one finding (head + control)."""
        return 2 * self.timeout_s + BUDGET_MARGIN_S

    def finding_need_s(self) -> float:
        """Worst case of one finding from the model call on: the model timeout,
        then the two runs."""
        return self.model_timeout_s + self.runs_need_s()

    def limits(self) -> SandboxLimits:
        return SandboxLimits(
            timeout_s=self.timeout_s,
            memory_mb=self.memory_mb,
            output_bytes=max(self.output_bytes * 4, 16_000),
            disk_mb=self.disk_mb,
            max_processes=self.max_processes,
        )

    def jail_options(self) -> JailOptions:
        return JailOptions(
            require_landlock=self.require_landlock,
            min_landlock_abi=self.min_landlock_abi,
            uid=self.jail_uid,
            gid=self.jail_gid,
            cgroup_parent=self.cgroup_parent,
        )


def proof_gate(settings: Settings, cfg: RepoConfig) -> str:
    """'' when this review may run proofs, else why not."""
    if not settings.proof_enabled:
        return "proof is off on this server (IDO_PROOF_ENABLED)"
    if not cfg.proof:
        return "the repository has not opted in (.ido.yml proof: true)"
    if cfg.teaching is not None:
        return "teaching mode"
    if settings.static_only:
        return "static-analysis-only mode"
    return ""


def docker_runtime_state(pc: ProofConfig) -> tuple[str, str]:
    """(state, problem) of the docker runtime check, run here (the proof
    worker): see ido.proof.sandbox.docker_runtime_check."""
    if not shutil.which(pc.docker_bin):
        return RUNTIME_CANNOT_CHECK, f"docker CLI not found ({pc.docker_bin})"
    return docker_runtime_check(pc.docker_runtime, pc.docker_bin)


def sandbox_unavailable(pc: ProofConfig) -> str:
    """'' when the configured sandbox can run here, else why not (fail closed)."""
    if pc.sandbox == "jail":
        return jail_probe(pc.require_landlock, pc.jail_options())
    if pc.sandbox == "docker":
        return docker_runtime_state(pc)[1]
    return f"unknown sandbox backend {pc.sandbox!r} (jail | docker)"


NOT_CHECKED = "not checked yet (the proof worker reports it)"
RUNTIME_UNKNOWN = "unknown"


def runtime_report(settings: Settings, *, connection: object | None = None) -> tuple[str, str]:
    """(state, words) of what the proof worker last reported about
    IDO_PROOF_DOCKER_RUNTIME; ('', '') when there is no runtime to check.
    state is ok | missing | cannot-check | unknown (no report, stale, Redis
    down). Reads Redis only, never runs docker (this is the API / CLI process,
    which has no docker). No Docker error text: the worker logs that."""
    from ido.proof.runtime_status import read_runtime_status

    pc = ProofConfig.from_settings(settings)
    if pc.sandbox != "docker" or not pc.docker_runtime:
        return "", ""
    try:
        status = read_runtime_status(settings, connection=connection)
    except Exception as exc:  # noqa: BLE001 - a health check never raises
        return RUNTIME_UNKNOWN, (
            f"unknown (could not read the proof worker's report: {type(exc).__name__})"
        )
    if status is None:
        return RUNTIME_UNKNOWN, NOT_CHECKED
    when = f"checked by the proof worker {int(status.age_s() // 60)} min ago"
    if status.state == RUNTIME_OK:
        return status.state, f"ok ({when})"
    if status.state == RUNTIME_MISSING:
        return status.state, f"not installed ({when}; details in the proof worker log)"
    return status.state, f"could not check ({when}; details in the proof worker log)"


def proof_sandbox_warning(
    settings: Settings,
    *,
    connection: object | None = None,
    report: tuple[str, str] | None = None,
) -> str:
    """'' unless proof is on and the sandbox settings will not work as
    written; then the warning `ido check-config` shows:
    IDO_PROOF_DOCKER_RUNTIME set for the jail backend (ignored), or a docker
    runtime the proof worker did not report as installed (proofs are skipped,
    never run under runc instead). Reads the worker's report from Redis;
    never runs docker or the jail probe here. report: runtime_report()'s
    result when the caller already has it (one Redis read, not two)."""
    if not settings.proof_enabled:
        return ""
    pc = ProofConfig.from_settings(settings)
    if pc.docker_runtime and pc.sandbox != "docker":
        return (
            f"IDO_PROOF_DOCKER_RUNTIME={pc.docker_runtime} is ignored: the proof sandbox is "
            f"{pc.sandbox} (set IDO_PROOF_SANDBOX=docker to use it)"
        )
    state, text = report if report is not None else runtime_report(settings, connection=connection)
    if state in ("", RUNTIME_OK):
        return ""
    return (
        f"IDO_PROOF_DOCKER_RUNTIME={pc.docker_runtime}: {text}. Proofs run only when the "
        "proof worker finds it installed (fail closed, never under runc instead)."
    )


def sandbox_label(settings: Settings) -> str:
    """The proof sandbox as `ido check-config` prints it."""
    pc = ProofConfig.from_settings(settings)
    if pc.sandbox != "docker":
        return pc.sandbox
    runtime = pc.docker_runtime or "default (runc)"
    if pc.docker_runtime == "runsc":
        runtime += ", gVisor"
    return f"docker, runtime {runtime}"


def severity_of(g: GatedFinding) -> str:
    sev = g.draft.severity
    return str(sev.value if hasattr(sev, "value") else sev)


# --- one test run ----------------------------------------------------------------


def _spec(
    pc: ProofConfig,
    language: str,
    filename: str,
    *,
    repo: str,
    scratch: str,
    support: str,
    src_dir: bool,
) -> RunSpec:
    if language == "python":
        python = pc.python or sys.executable
        # docker: the image's own interpreter; the jail execs an absolute path
        python = "python" if pc.sandbox == "docker" else (shutil.which(python) or python)
        return python_spec(
            python=python,
            repo=repo,
            filename=filename,
            scratch=scratch,
            support=support,
            src_dir=src_dir,
        )
    # the jail execs argv[0] directly: it must be an absolute path
    node = "node" if pc.sandbox == "docker" else (shutil.which(pc.node) or pc.node)
    return node_spec(
        node=node, language=language, filename=filename, scratch=scratch, support=support
    )


def run_test(
    pc: ProofConfig,
    *,
    workdir: Path,
    repo: Path,
    support: Path,
    language: str,
    filename: str,
    expected_exception: str,
    finding_file: str = "",
) -> tuple[Verdict, SandboxResult]:
    """Run one proof test file (already at the repo root) and classify it."""
    scratch = workdir / f"scratch-{uuid.uuid4().hex[:8]}"
    scratch.mkdir()
    src_dir = (repo / "src").is_dir()
    if pc.sandbox == "docker":
        image = pc.docker_image_python if language == "python" else pc.docker_image_node
        if not image:
            res = SandboxResult(
                backend="docker",
                returncode=None,
                output="",
                error=f"no docker image configured for {language} "
                "(IDO_PROOF_DOCKER_IMAGE_PYTHON / IDO_PROOF_DOCKER_IMAGE_NODE)",
            )
            return Verdict("error", res.error), res
        spec = _spec(
            pc,
            language,
            filename,
            repo="/work",
            scratch="/scratch",
            support="/support",
            src_dir=src_dir,
        )
        res = run_docker(
            spec.argv,
            image=image,
            repo=repo,
            scratch=scratch,
            mounts=[(support, "/support")],
            env={**spec.env, "IDO_PROOF_RESULT_PATH": f"/ido-result/{DOCKER_RESULT_NAME}"},
            limits=pc.limits(),
            docker_bin=pc.docker_bin,
            runtime=pc.docker_runtime,
        )
    else:
        spec = _spec(
            pc,
            language,
            filename,
            repo=str(repo),
            scratch=str(scratch),
            support=str(support),
            src_dir=src_dir,
        )
        res = run_jail(
            spec.argv,
            cwd=repo,
            ro=[repo, support, *spec.ro],
            scratch=scratch,
            env=spec.env,
            limits=pc.limits(),
            options=pc.jail_options(),
            result_channel=True,
        )
    if not res.ran:
        return Verdict("error", f"sandbox: {res.error}"), res
    records = parse_records(res.result, nonce=res.nonce)
    if res.quota_exceeded:
        return Verdict(
            "error", f"the test hit the scratch quota: {res.quota_exceeded}", records
        ), res
    verdict = classify(
        language,
        records,
        expected_exception=expected_exception,
        timed_out=res.timed_out,
        returncode=res.returncode,
        finding_file=finding_file,
    )
    if verdict.status == "error" and not records:
        if "No module named pytest" in res.output:
            verdict = Verdict("error", "pytest is not installed for the proof interpreter")
        elif oom := _v8_out_of_memory(res.output):
            verdict = Verdict(
                "error",
                f"node ran out of address space ({oom}) under "
                f"IDO_PROOF_MEMORY_MB={pc.memory_mb}: no test ran",
            )
        elif res.returncode not in (0, 1, None):
            verdict = Verdict("error", f"the test runner exited {res.returncode}: no test ran")
    return verdict, res


_V8_OOM = "Fatal process out of memory:"


def _v8_out_of_memory(output: str) -> str:
    """V8's reason when node died reserving memory, else "".

    V8 crashes on purpose (SIGTRAP, exit -5) when it cannot reserve its heap
    or code range under RLIMIT_AS; Node 24 reserves more than 22 at start-up
    (docs/proof.md "Node version and IDO_PROOF_MEMORY_MB").
    """
    for line in output.splitlines():
        _, sep, reason = line.partition(_V8_OOM)
        if sep:
            return reason.strip()[:120] or "V8 fatal out of memory"
    return ""


# --- the control run on the base commit -----------------------------------------

# a base run that fails this way means "the base has no such code path"
# (the module, function or name the test calls is new in the PR)
_NO_CODE_PATH = frozenset(
    {"ImportError", "ModuleNotFoundError", "AttributeError", "NameError", "ReferenceError"}
)
_NO_CODE_PATH_JS = frozenset({"ERR_MODULE_NOT_FOUND", "MODULE_NOT_FOUND"})
_IMPORT_FAILURE = ("ImportError", "ModuleNotFoundError", "cannot import name")


def _missing_code(r: RunRecord) -> bool:
    if r.phase == "collect":
        return any(m in r.message for m in _IMPORT_FAILURE)
    if r.exc_type in _NO_CODE_PATH or r.code in _NO_CODE_PATH_JS:
        return True
    # node: `import { x } from './a.mjs'` where a.mjs has no export x yet
    return r.exc_type == "SyntaxError" and "export" in r.message


def base_lacks_code_path(verdict: Verdict) -> bool:
    """The base run could not reach the code under test (vs. a real failure)."""
    failed = [r for r in verdict.records if r.outcome == "failed"]
    return bool(failed) and all(_missing_code(r) for r in failed)


def control_outcome(
    head: Verdict, base: Verdict | None, *, file_on_base: bool, finding_file: str
) -> tuple[str, str]:
    """(status, reason) for a test that is PROVEN on the head, given the base run.

    PROVEN needs: it fails on the head AND passes on the base. When the base
    has no such code path (new file / function), the head failure must be an
    AssertionError, or the bug's exception raised from the finding's file."""
    if base is not None and base.status == "passed":
        return "proven", f"{head.reason} on the PR head and passes on the base commit"
    if base is not None and base.status == "proven":
        return (
            "not_proven",
            "the test also fails on the base commit: it does not show a bug this PR adds",
        )
    if not file_on_base or (base is not None and base_lacks_code_path(base)):
        ok = [
            r
            for r in head.records
            if r.phase == "call"
            and r.outcome == "failed"
            and (r.exc_type == "AssertionError" or has_frame_in(r, finding_file))
        ]
        if ok:
            return "proven", f"{head.reason} on the PR head; the code is new (no base code path)"
        return (
            "error",
            "the code is new in the PR and the failure is neither an assertion "
            f"nor raised from {finding_file}",
        )
    why = base.reason if base is not None else "no base run"
    return "error", f"control run on the base commit was inconclusive: {why}"[:300]


# --- the stage -------------------------------------------------------------------


JS_NOT_POSTED = (
    "JavaScript / TypeScript proof tests are not posted in PR comments; "
    "the test is available in the Ido dashboard"
)


class HeadIndex:
    """What the posting rules need from one PR head tree, computed once.

    The RepoIndex (module table and the whole-tree patch scan: about 7 s at
    20k files) and the posted-command blockers are built on first use and
    reused for every finding of the review. The scan runs eagerly at build
    time, before any proof test is written into the copy, so every finding is
    vetted against the pristine head tree (what a maintainer checks out)."""

    def __init__(self, head_sha: str, root: Path) -> None:
        self.head_sha = head_sha
        self.root = root
        self._index: RepoIndex | None = None
        self._blockers: list[str] | None = None
        self.builds = 0

    def index(self) -> RepoIndex:
        if self._index is None:
            self.builds += 1
            index = RepoIndex.from_root(self.root)
            index.tainted()  # the expensive whole-tree scan, once
            self._index = index
        return self._index

    def blockers(self) -> list[str]:
        if self._blockers is None:
            self._blockers = posted_command_blockers(self.root)
        return list(self._blockers)


# the proof stage's own test files, dropped at the root of the copy after the
# index is built (ido.proof.runners.proof_filename); not part of the head tree
_PROOF_TEST_FILE = re.compile(r"(test_ido_proof_[a-z0-9_]+\.py|ido_proof_[a-z0-9_]+\.test\.m[jt]s)")


def tree_fingerprint(root: Path) -> str:
    """A digest of what is in the tree at root.

    Every entry (except .git and the proof stage's own root-level test files)
    by relative path and kind; files by size, mtime, ctime, inode and mode;
    directories by mode; symlinks by target. The files the index reads
    (every .py source up to the index's own size cap, _PY_MAX_SOURCE_BYTES)
    also by a sha256 of their body: an edit that keeps size and mtime on a
    file system with a coarse ctime still changes the digest. An unreadable
    tree or file gets a digest of its own error (never equal to a readable
    one). Cost: docs/proof.md ("HeadIndexCache")."""
    digest = hashlib.sha256()
    try:
        top = root.resolve(strict=True)
        digest.update(f"root\0{top}\0".encode())
    except OSError as exc:
        digest.update(f"error\0{type(exc).__name__}\0".encode())
        return digest.hexdigest()

    def failed(exc: OSError) -> None:
        digest.update(f"walk-error\0{exc.filename}\0{type(exc).__name__}\0".encode())

    for dirpath, dirnames, filenames in os.walk(top, onerror=failed):  # no symlink follow
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        rel_dir = Path(dirpath).relative_to(top)
        for name in sorted(dirnames) + sorted(filenames):
            if rel_dir == Path(".") and _PROOF_TEST_FILE.fullmatch(name):
                continue
            rel = (rel_dir / name).as_posix()
            path = Path(dirpath) / name
            try:
                st = path.lstat()
                if path.is_symlink():
                    line = f"l\0{rel}\0{os.readlink(path)}\0{st.st_ctime_ns}"
                elif path.is_dir():
                    line = f"d\0{rel}\0{st.st_mode}"
                else:
                    line = (
                        f"f\0{rel}\0{st.st_size}\0{st.st_mtime_ns}\0{st.st_ctime_ns}"
                        f"\0{st.st_ino}\0{st.st_mode}"
                    )
                    # only a regular file is read: a FIFO or device named
                    # *.py would block (or never end) the hash
                    if (
                        name.endswith(".py")
                        and stat.S_ISREG(st.st_mode)
                        and st.st_size <= _PY_MAX_SOURCE_BYTES
                    ):
                        line += "\0" + hashlib.sha256(path.read_bytes()).hexdigest()
            except OSError as exc:
                line = f"e\0{rel}\0{type(exc).__name__}"
            digest.update(line.encode("utf-8", "surrogateescape") + b"\n")
    return digest.hexdigest()


class HeadIndexCache:
    """HeadIndex per head tree for one proof run (one review = one head).

    Keyed by head sha, the resolved tree path AND a fingerprint of the tree
    (tree_fingerprint), taken when the HeadIndex is created and checked on
    every get: a tree whose content changed since (same sha, same path) gets
    a new index, so a cached index never stands in for different content.
    The proof stage's own test files are left out of the fingerprint: the
    index is of the pristine head, built before any of them is written.

    Deferred PR-comment proofs only; prodfix (ido.prodfix.prove) indexes each
    of its own copies afresh and never uses this cache."""

    def __init__(self) -> None:
        self._by_key: dict[tuple[str, str], tuple[str, HeadIndex]] = {}
        self._dropped_builds = 0  # builds of indexes replaced after the tree changed

    def get(self, head_sha: str, root: Path) -> HeadIndex:
        key = (head_sha, os.path.realpath(root))
        fingerprint = tree_fingerprint(root)
        hit = self._by_key.get(key)
        if hit is None or hit[0] != fingerprint:
            if hit is not None:
                self._dropped_builds += hit[1].builds
            hit = (fingerprint, HeadIndex(head_sha, root))
            self._by_key[key] = hit
        return hit[1]

    @property
    def builds(self) -> int:
        return sum(h.builds for _f, h in self._by_key.values()) + self._dropped_builds


def _posting(code: str, language: str, repo: Path, head: HeadIndex | None = None) -> dict:
    """What of a proof may appear in the PR comment (ido.proof.vet).

    Postable or not, the test runs (the sandbox is the boundary); a refused
    test's code is never posted, only its failure output.

    - JavaScript / TypeScript: the code is never posted (6 Dec 2026: the
      token grammar was escaped twice). The grammar still runs, as an extra
      check for the dashboard view (grammar_ok / grammar_reason).
    - Python: posted only inside the grammar, with every imported name
      resolved against the head tree; the run command only when the head tree
      has nothing that could stand in for pytest (posted_command_blockers).
    """
    if language != "python":
        reason = vet_test_code(code, language)
        return {
            "shareable": False,
            "vet_reason": JS_NOT_POSTED,
            "grammar_ok": not reason,
            **({"grammar_reason": reason[:300]} if reason else {}),
        }
    head = head if head is not None else HeadIndex("", repo)
    reason = vet_test_code(code, language, repo_modules=head.index())
    out: dict = {"shareable": not reason, "grammar_ok": not reason}
    if reason:
        out["vet_reason"] = reason[:300]
        out["grammar_reason"] = reason[:300]
    blockers = head.blockers()
    if blockers:
        out["command"] = ""
        out["command_withheld"] = (
            "the repository has its own " + ", ".join(blockers[:5]) + " on the import path, "
            "so no run command is posted"
        )[:300]
    return out


def _layout(root: Path, limit: int = 400) -> list[str]:
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        rel_dir = Path(dirpath).relative_to(root)
        for name in sorted(filenames):
            out.append((rel_dir / name).as_posix())
            if len(out) >= limit:
                return out
    return out


def _write_test(repo: Path, filename: str, code: str) -> None:
    """Drop the test at the root of the read-only copy (root briefly writable)."""
    repo.chmod(0o755)
    try:
        target = repo / filename
        target.write_text(code if code.endswith("\n") else code + "\n", encoding="utf-8")
        target.chmod(0o444)
    finally:
        repo.chmod(0o555)


def _record(
    session: Session,
    *,
    job_id: uuid.UUID | None,
    g: GatedFinding,
    row: Finding | None,
    proof: dict,
) -> None:
    g.proof = proof
    status = proof["status"]
    if row is not None:
        row.proof_status = status
        row.proof = proof
        session.add(
            GateCheck(
                finding_id=row.id,
                check_name="proof",
                result=(
                    CheckResult.pass_
                    if status == "proven"
                    else CheckResult.skipped
                    if status == "skipped"
                    else CheckResult.warn
                ).value,
                detail={"status": status, "reason": str(proof.get("reason", ""))[:300]},
            )
        )
    runner = proof.get("runner") or {}
    audit(
        session,
        actor=ACTOR,
        action="finding_proof",
        entity_type="finding",
        entity_id=g.external_key,
        job_id=job_id,
        payload={
            "status": status,
            "reason": str(proof.get("reason", ""))[:300],
            "language": proof.get("language"),
            "command": proof.get("command"),
            "backend": runner.get("backend"),
            "isolation": runner.get("isolation"),
            "returncode": runner.get("returncode"),
            "duration_s": runner.get("duration_s"),
            "cost_usd": proof.get("cost_usd", 0.0),
            "head_sha": proof.get("head_sha"),
        },
    )


def run_proof_stage(
    session: Session,
    *,
    job_id: uuid.UUID | None,
    repo_full_name: str,
    github: object,
    head_sha: str,
    findings: list[GatedFinding],
    rows: dict[str, Finding],
    client: LLMClient,
    cfg: RepoConfig,
    settings: Settings | None = None,
    time_left: Callable[[], float] | None = None,
    base_sha: str = "",
    on_result: Callable[[GatedFinding, dict], None] | None = None,
    indexes: HeadIndexCache | None = None,
) -> dict:
    """Prove what can be proved. Returns the meta stored on review.models["proof"].

    base_sha: the PR's base commit, for the control run (a test that fails on
    the head must pass there). Without it nothing can be PROVEN.
    on_result: called once per candidate as soon as its outcome is recorded
    (the deferred job edits the posted comment from it); an exception it
    raises is the caller's own and is not caught here.
    indexes: the per-review HeadIndex cache (a fresh one when None); the head
    tree is indexed once, however many findings are proved.

    Never raises for a proof problem: the review always continues. The caller
    commits (the rows, gate checks and audit events are in its session).
    """
    s = settings or get_settings()
    reason = proof_gate(s, cfg)
    if reason:
        return {"enabled": False, "reason": reason}
    serious = [g for g in findings if severity_of(g) in SERIOUS]
    pc = ProofConfig.from_settings(s)
    meta: dict = {
        "enabled": True,
        "backend": pc.sandbox,
        "candidates": len(serious),
        "attempted": 0,
        "cost_usd": 0.0,
        **{k: 0 for k in STATUSES},
    }
    if not serious:
        return meta
    started = time.monotonic()

    def done(g: GatedFinding, proof: dict) -> None:
        proof.setdefault("head_sha", head_sha)
        meta[proof["status"]] += 1
        _record(session, job_id=job_id, g=g, row=rows.get(g.external_key), proof=proof)
        if on_result is not None:
            on_result(g, proof)

    indexes = indexes if indexes is not None else HeadIndexCache()

    def out_of_time(need_s: float) -> bool:
        return time_left is not None and time_left() < need_s

    def stop(pos: int) -> None:
        left = serious[pos:]
        meta["budget_stopped"] = len(left)
        meta["budget_stopped_keys"] = [x.external_key for x in left]

    unavailable = sandbox_unavailable(pc)
    if unavailable:
        for g in serious:
            done(g, {"status": "skipped", "reason": f"sandbox unavailable: {unavailable}"})
        meta["unavailable"] = unavailable
        _finish(session, job_id, meta, started)
        return meta

    workdir = Path(tempfile.mkdtemp(prefix="ido-proof-"))
    repo = workdir / "repo"
    base_repo = workdir / "base"
    support = workdir / "support"
    snapshot_error = ""
    have_snapshot = False
    base_error = "" if base_sha else "no base commit for the control run"
    have_base = False
    spent = 0.0
    try:
        for pos, g in enumerate(serious):
            path = g.draft.file_path
            language = language_for(path)
            if language is None:
                done(g, {"status": "skipped", "reason": f"no proof runner for {Path(path).suffix}"})
                continue
            if meta["attempted"] >= pc.max_attempts:
                done(
                    g,
                    {
                        "status": "skipped",
                        "reason": f"per-review cap of {pc.max_attempts} proof attempt(s)",
                    },
                )
                continue
            if spent >= pc.max_usd:  # 0 = no model spend allowed
                done(g, {"status": "skipped", "reason": "per-review proof cost cap reached"})
                continue
            # the time budget counts everything: the download and index build
            # (measured, the clock is live), the model call (its timeout is the
            # worst case) and the two sandbox runs. Not enough left: stop here and
            # leave this and every later finding untouched (no record, no edit).
            if out_of_time(pc.finding_need_s()):
                stop(pos)
                break
            if not have_snapshot and not snapshot_error:
                try:
                    fetch_snapshot(
                        github,
                        repo_full_name,
                        head_sha,
                        repo,
                        max_bytes=pc.snapshot_max_mb * 1_000_000,
                    )
                    install_support(support)
                    make_read_only(repo)
                    make_read_only(support)
                    have_snapshot = True
                    if any(language_for(x.draft.file_path) == "python" for x in serious):
                        # index the pristine head tree now, before any test is written
                        indexes.get(head_sha, repo).index()
                except (SnapshotError, OSError) as exc:
                    snapshot_error = f"repository snapshot failed: {exc}"[:300]
            if snapshot_error:
                done(g, {"status": "error", "reason": snapshot_error})
                continue
            rel = safe_relative(path)
            source_path = repo / rel if rel is not None else None
            if source_path is None or not source_path.is_file():
                done(g, {"status": "error", "reason": "the file is not in the PR head snapshot"})
                continue
            # the download and the index build above took real time: check again
            # with the model call's worst case before starting it
            if out_of_time(pc.finding_need_s()):
                stop(pos)
                break
            meta["attempted"] += 1
            brief = FindingBrief(
                key=g.external_key,
                file_path=path,
                line_start=g.draft.line_start,
                line_end=g.draft.line_end,
                severity=severity_of(g),
                category=str(getattr(g.draft.category, "value", g.draft.category)),
                title=g.draft.title,
                description=g.draft.description,
                evidence=list(g.draft.evidence),
            )
            try:
                draft, usage, version = write_proof(
                    client,
                    brief,
                    language=language,
                    source=source_path.read_text(encoding="utf-8", errors="replace"),
                    layout=_layout(repo),
                )
            except BudgetExceeded as exc:
                done(g, {"status": "skipped", "reason": f"cost cap: {exc}"[:300]})
                pc.max_attempts = meta["attempted"]  # nothing more this review
                continue
            except LLMError as exc:
                done(g, {"status": "error", "reason": f"model call failed: {exc}"[:300]})
                continue
            spent += float(usage.cost_usd or 0.0)
            meta["cost_usd"] = round(spent, 6)
            filename = proof_filename(language, g.external_key)
            proof: dict = {
                "language": language,
                "test_file": filename,
                "test_code": draft.test_code,
                "command": posted_command(
                    language,
                    filename,
                    image_python=pc.posted_image_python,
                    image_node=pc.posted_image_node,
                ),
                "expected_exception": draft.expected_exception or "AssertionError",
                "explanation": draft.explanation[:500],
                "model": usage.model,
                "prompt_version": version,
                "cost_usd": round(float(usage.cost_usd or 0.0), 6),
            }
            problem = check_draft(draft, language)
            if problem:
                done(g, {**proof, "status": "error", "reason": problem})
                continue
            proof.update(_posting(draft.test_code, language, repo, indexes.get(head_sha, repo)))
            if out_of_time(pc.runs_need_s()):
                # the model call overran its timeout (retries): no room for both runs
                stop(pos)
                break
            try:
                _write_test(repo, filename, draft.test_code)
                verdict, res = run_test(
                    pc,
                    workdir=workdir,
                    repo=repo,
                    support=support,
                    language=language,
                    filename=filename,
                    expected_exception=proof["expected_exception"],
                    finding_file=rel.as_posix() if rel is not None else path,
                )
            except OSError as exc:
                done(g, {**proof, "status": "error", "reason": f"sandbox: {exc}"[:300]})
                continue
            status = {"proven": "proven", "passed": "not_proven"}.get(verdict.status, "error")
            reason = verdict.reason
            control: dict = {}
            if status == "proven" and out_of_time(pc.timeout_s + BUDGET_MARGIN_S):
                # no time for the control run: nothing can be PROVEN, stop cleanly
                stop(pos)
                break
            if status == "proven":
                # control run: the same test on the base commit must PASS
                if not have_base and not base_error:
                    try:
                        fetch_snapshot(
                            github,
                            repo_full_name,
                            base_sha,
                            base_repo,
                            max_bytes=pc.snapshot_max_mb * 1_000_000,
                        )
                        make_read_only(base_repo)
                        have_base = True
                    except (SnapshotError, OSError) as exc:
                        base_error = f"base snapshot failed: {exc}"[:300]
                if base_error:
                    status, reason = "error", f"control run impossible: {base_error}"
                    control = {"base_sha": base_sha, "outcome": "unavailable", "reason": base_error}
                else:
                    status, reason, control = _control_run(
                        pc,
                        workdir=workdir,
                        base_repo=base_repo,
                        support=support,
                        language=language,
                        filename=filename,
                        code=draft.test_code,
                        expected_exception=proof["expected_exception"],
                        finding_file=rel.as_posix() if rel is not None else path,
                        head=verdict,
                    )
                    control["base_sha"] = base_sha
            done(
                g,
                {
                    **proof,
                    "status": status,
                    "reason": reason,
                    **({"control": control} if control else {}),
                    "runner": {
                        "backend": res.backend,
                        "isolation": res.isolation,
                        "returncode": res.returncode,
                        "timed_out": res.timed_out,
                        "duration_s": res.duration_s,
                        "output": _tail(res.output, pc.output_bytes),
                    },
                    "tests": [
                        {
                            "test": r.test,
                            "outcome": r.outcome,
                            "exc_type": r.exc_type or r.code,
                            "message": r.message[:200],
                        }
                        for r in verdict.records[:20]
                    ],
                },
            )
    finally:
        remove_tree(workdir)
    meta["index_builds"] = indexes.builds
    _finish(session, job_id, meta, started)
    return meta


def _control_run(
    pc: ProofConfig,
    *,
    workdir: Path,
    base_repo: Path,
    support: Path,
    language: str,
    filename: str,
    code: str,
    expected_exception: str,
    finding_file: str,
    head: Verdict,
) -> tuple[str, str, dict]:
    """Run the head-proven test on the base copy; (status, reason, control meta)."""
    file_on_base = (base_repo / finding_file).is_file()
    base: Verdict | None = None
    meta: dict = {}
    try:
        _write_test(base_repo, filename, code)
        base, bres = run_test(
            pc,
            workdir=workdir,
            repo=base_repo,
            support=support,
            language=language,
            filename=filename,
            expected_exception=expected_exception,
            finding_file=finding_file,
        )
        meta = {
            "returncode": bres.returncode,
            "timed_out": bres.timed_out,
            "duration_s": bres.duration_s,
            "base_status": base.status,
            "base_reason": base.reason[:300],
        }
    except OSError as exc:
        meta = {"base_status": "error", "base_reason": f"sandbox: {exc}"[:300]}
    finally:
        with contextlib.suppress(OSError):
            base_repo.chmod(0o755)
            (base_repo / filename).unlink(missing_ok=True)
            base_repo.chmod(0o555)
    status, reason = control_outcome(
        head, base, file_on_base=file_on_base, finding_file=finding_file
    )
    meta["outcome"] = (
        "passed_on_base"
        if base is not None and base.status == "passed"
        else ("no_base_code_path" if status == "proven" else status)
    )
    meta["file_on_base"] = file_on_base
    return status, reason, meta


def _tail(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return "[... earlier output cut ...]\n" + text[-limit:]


def _finish(session: Session, job_id: uuid.UUID | None, meta: dict, started: float) -> None:
    meta["duration_s"] = round(time.monotonic() - started, 3)
    audit(
        session,
        actor=ACTOR,
        action="proof_stage_completed",
        entity_type="review_job",
        entity_id=str(job_id) if job_id else "",
        job_id=job_id,
        payload=dict(meta),
    )

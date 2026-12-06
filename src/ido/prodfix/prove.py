"""Prove a fix: the regression test must fail before it and pass after it.

Steps, each in the jail (ido.prodfix.sandbox), on the repository at the fix
base commit:
  1. add the generated test, run it on the UNFIXED code: it must fail, and it
     must reproduce THE production error (reproduces_error): one of its
     failing tests raised exactly the production exception type, read from
     the structured records of Ido's own runner (exc_type / exc_qualname,
     as ido.proof does), never from the text output, and raised from
     repository code: the stack goes from the test into a repository file
     other than the test (a test that raises the type itself, or whose own
     assert fails, does not reproduce anything)
  2. apply the fix, run the test again: it must pass
  3. if the repo configured a test command, run it on the fixed code

A production type that is missing or generic (GENERIC_ERROR_TYPES: Error,
Exception, BaseException, AssertionError, RuntimeError) says too little to
tell one failure from another: `type_problem` is set and regression_proven
is false, so the incident is PR only.

The structured records are the only evidence. A qualified production type
(module.Name; Sentry's `module` is joined on in ido.prodfix.events) must
equal the raised type's module.QualName; a bare name matches a builtin of
that name exactly (Python) or the error's name (JavaScript, which has no
modules for error types).

Before step 1 the test is vetted (ido.prodfix.testvet: dd-proof's
allowlist, and no reading of the fixed file's source). Every repository
name it imports must resolve (ido.proof.vet.RepoIndex) in BOTH trees it runs
on: the unfixed tree of step 1 and the patched tree of step 2, each indexed
from its own copy right here (prodfix shares no index or cache with the
deferred PR-comment proofs). A test that fails vetting still runs, so the PR
shows what it does, but `test_vetted` is false and the merge policy never
auto-merges it. The two index scans run under `vet_deadline` (a share of
the job's time budget, ido.prodfix.worker): past it the scan stops, the
test counts as not vetted (PR only) and a warning is logged.

Every stored proof carries VET_VERSION. The merge policy accepts only the
current one: a proof made under older, weaker rules stays PR only.

Every run gets its OWN freshly extracted copy of the repository (made
read-only, plus the jail's Landlock rule) and its own empty scratch dir. So
nothing one run writes can be seen by the next: a test cannot drop a marker
on its first run and pass on its second to fake "fails before, passes after".

Model-chosen paths (the fix target, the test file) are validated and joined
with ido.fixes.paths.safe_join: relative, no '..', inside the copy, no
symlink on the way.
"""

from __future__ import annotations

import logging
import os
import tempfile
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ido.fixes.paths import safe_join
from ido.prodfix.sandbox import (
    REGRESSION_PROGRAM,
    RunResult,
    SandboxConfig,
    SandboxUnavailable,
    run_sandboxed,
    safe_extract,
)
from ido.prodfix.testvet import vet_regression_test
from ido.proof.runners import RunRecord
from ido.proof.snapshot import make_read_only, remove_tree
from ido.proof.vet import IndexDeadline, RepoIndex

logger = logging.getLogger("ido.prodfix.prove")

Runner = Callable[[list[str], Path], RunResult]

# 2: fix 7 (reproduces_error from structured records, the generic-type
# refusal, the index time budget). 1 (or none): the output-substring rule.
VET_VERSION = 2

# production types too generic to show THE error was reproduced
GENERIC_ERROR_TYPES = frozenset(
    {"Error", "Exception", "BaseException", "AssertionError", "RuntimeError"}
)
_BUILTIN_PREFIXES = ("builtins.", "exceptions.")


def _normal_type(name: str) -> str:
    name = name.strip()
    for prefix in _BUILTIN_PREFIXES:
        if name.startswith(prefix):
            return name[len(prefix) :]
    return name


def production_type_problem(error_type: str) -> str:
    """'' when the production error type is specific enough to prove, else why not."""
    want = _normal_type(error_type)
    if not want:
        return "the production event names no error type"
    short = want.rsplit(".", 1)[-1]
    if short in GENERIC_ERROR_TYPES:
        return f"the production error type {short} is too generic to prove a reproduction"
    return ""


def type_matches(error_type: str, rec: RunRecord) -> bool:
    """The record's exception is exactly the production type (see the module doc)."""
    want = _normal_type(error_type)
    if not want:
        return False
    if rec.exc_qualname:  # python: module.QualName
        return _normal_type(rec.exc_qualname) == want
    return "." not in want and rec.exc_type == want  # javascript: the error's name


def raised_from_repo(rec: RunRecord, root: Path, test_path: str) -> str:
    """The repository file the exception came out of, or '' when it did not
    come from repository code: after the test file's last frame on the stack
    there must be a frame in the repository copy that is not the test."""
    top = os.path.realpath(root)
    test_file = os.path.realpath(os.path.join(top, test_path))

    def real(frame: str) -> str:
        return os.path.realpath(frame) if os.path.isabs(frame) else ""

    frames = [real(f) for f in rec.frames]
    last_test = max((i for i, f in enumerate(frames) if f == test_file), default=-1)
    if last_test < 0:
        return ""
    for f in reversed(frames[last_test + 1 :]):
        if f and f != test_file and f.startswith(top + os.sep):
            return os.path.relpath(f, top)
    return ""


@dataclass
class Proof:
    ran: bool = False
    failed_before: bool = False
    reproduces_error: bool = False  # the production type, raised from repository code
    raised: str = ""  # what the failing run raised (qualified type, from the records)
    raised_from: str = ""  # the repository file it came out of
    type_problem: str = ""  # the production type is missing / generic: never proven
    passed_after: bool = False
    existing_tests: str = "not_configured"  # not_configured | passed | failed
    isolation: str = ""
    test_vetted: bool = False  # passed ido.prodfix.testvet (allowlist, no source reading)
    vet_problem: str = ""
    note: str = ""
    before_output: str = ""
    after_output: str = ""
    tests_output: str = ""
    steps: list[str] = field(default_factory=list)
    vet_version: int = VET_VERSION

    @property
    def regression_proven(self) -> bool:
        return (
            self.ran
            and self.failed_before
            and self.reproduces_error
            and not self.type_problem
            and self.passed_after
        )

    def to_dict(self) -> dict:
        d = asdict(self)
        d["regression_proven"] = self.regression_proven
        for key in ("before_output", "after_output", "tests_output"):
            d[key] = d[key][-3000:]
        return d


def regression_command(test_path: str) -> list[str] | None:
    """The regression run: Ido's runner with structured records (ido.prodfix.sandbox)."""
    if test_path.endswith((".py", ".js", ".mjs", ".cjs")):
        return [REGRESSION_PROGRAM, test_path]
    return None


def default_runner(cfg: SandboxConfig) -> Runner:
    def run(argv: list[str], cwd: Path) -> RunResult:
        return run_sandboxed(argv, cwd, cfg=cfg)

    return run


class _Unpack(Exception):
    pass


def _fresh_tree(tarball: bytes, parent: Path, files: dict[str, str]) -> Path:
    """A new read-only copy of the repository with `files` written into it."""
    parent.mkdir()
    root = parent / "repo"
    root.mkdir()
    try:
        safe_extract(tarball, root)
    except (ValueError, OSError) as exc:
        raise _Unpack(f"repository could not be unpacked: {exc}") from exc
    for rel, content in files.items():
        try:
            target = safe_join(root, rel)
        except ValueError as exc:
            raise _Unpack(f"refused path: {exc}") from exc
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    make_read_only(root)
    return root


def _vet_on_both(
    code: str,
    *,
    test_path: str,
    fix_path: str,
    unfixed: Path,
    fixed: Path,
    deadline: float | None = None,
) -> str:
    """'' when the test passes vetting against the unfixed AND the patched tree.

    A fresh RepoIndex per tree, built from the copy the test runs in: never a
    cached index, so the patched tree's own content is what gets resolved.
    Past `deadline` (time.monotonic()) the scan stops: not vetted (fail closed)."""
    started = time.monotonic()
    for label, root in (("", unfixed), ("on the fixed tree: ", fixed)):
        try:
            index = RepoIndex.from_root(root, deadline=deadline)
            problem = vet_regression_test(
                code, test_path=test_path, fix_path=fix_path, repo_modules=index
            )
        except IndexDeadline:
            logger.warning(
                "prodfix vetting ran out of its time budget after %.1fs (%s tree): PR only",
                time.monotonic() - started,
                "fixed" if label else "unfixed",
            )
            return (
                "vetting ran out of the job's time budget while indexing the "
                + ("fixed" if label else "unfixed")
                + " tree"
            )
        if problem:
            return label + problem
    return ""


def _reproduction(
    proof: Proof, records: tuple[RunRecord, ...], error_type: str, root: Path, test_path: str
) -> None:
    failed = [r for r in records if r.phase == "call" and r.outcome == "failed"]
    if failed:
        first = failed[0]
        proof.raised = (first.exc_qualname or first.exc_type or first.code)[:200]
    for rec in failed:
        if not type_matches(error_type, rec):
            continue
        where = raised_from_repo(rec, root, test_path)
        if where:
            proof.reproduces_error = True
            proof.raised = (rec.exc_qualname or rec.exc_type)[:200]
            proof.raised_from = where[:300]
            return


def prove_fix(
    tarball: bytes,
    *,
    fix_path: str,
    fixed_content: str,
    test_path: str,
    test_code: str,
    error_type: str,
    test_command: list[str],
    runner: Runner,
    vet_deadline: float | None = None,
) -> Proof:
    proof = Proof(type_problem=production_type_problem(error_type))
    cmd = regression_command(test_path)
    if cmd is None:
        proof.note = f"no runner for {test_path!r} (python and javascript tests are supported)"
        return proof
    with tempfile.TemporaryDirectory(prefix="ido-prodfix-") as tmp:
        runs = Path(tmp)
        runs.chmod(0o711)  # a separate jail uid (IDO_PROOF_JAIL_UID) must traverse it
        counter = iter(range(1, 100))

        def tree(files: dict[str, str]) -> Path:
            return _fresh_tree(tarball, runs / f"run-{next(counter)}", files)

        try:
            first = tree({test_path: test_code})
            fixed = tree({test_path: test_code, fix_path: fixed_content})
            proof.vet_problem = _vet_on_both(
                test_code,
                test_path=test_path,
                fix_path=fix_path,
                unfixed=first,
                fixed=fixed,
                deadline=vet_deadline,
            )[:300]
            proof.test_vetted = not proof.vet_problem
            before = runner(cmd, first)
            proof.ran = True
            proof.isolation = before.isolation
            proof.before_output = before.output
            proof.failed_before = not before.passed and not before.timed_out
            _reproduction(proof, before.records, error_type, first, test_path)
            proof.steps.append(
                f"before fix: exit {before.returncode}" + (" (timeout)" if before.timed_out else "")
            )

            after = runner(cmd, fixed)  # its own copy: the before run never touched it
            proof.after_output = after.output
            proof.passed_after = after.passed
            proof.steps.append(
                f"after fix: exit {after.returncode}" + (" (timeout)" if after.timed_out else "")
            )

            if test_command and test_command[0] == REGRESSION_PROGRAM:
                proof.existing_tests = "failed"
                proof.steps.append("repo tests: refused (reserved program name)")
            elif test_command:
                tests = runner(test_command, tree({test_path: test_code, fix_path: fixed_content}))
                proof.tests_output = tests.output
                proof.existing_tests = "passed" if tests.passed else "failed"
                proof.steps.append(f"repo tests: exit {tests.returncode}")
        except _Unpack as exc:
            proof.ran = False
            proof.note = str(exc)[:300]
        except SandboxUnavailable as exc:
            proof.ran = False
            proof.note = str(exc)[:300]
        except (OSError, ValueError) as exc:  # the program is refused / does not exist
            proof.note = f"sandbox run failed: {exc}"[:300]
        finally:
            for child in runs.iterdir():
                remove_tree(child)  # read-only copies: restore write bits first
    return proof

"""Prove a fix: the regression test must fail before it and pass after it.

Steps, each in the jail (ido.prodfix.sandbox), on the repository at the fix
base commit:
  1. add the generated test, run it on the UNFIXED code: it must fail, and its
     output must name the production error type (it reproduces THAT error,
     not an import error or a typo in the test)
  2. apply the fix, run the test again: it must pass
  3. if the repo configured a test command, run it on the fixed code

Before step 1 the test is vetted (ido.prodfix.testvet: dd-proof's
allowlist, and no reading of the fixed file's source). Every repository
name it imports must resolve (ido.proof.vet.RepoIndex) in BOTH trees it runs
on: the unfixed tree of step 1 and the patched tree of step 2, each indexed
from its own copy right here (prodfix shares no index or cache with the
deferred PR-comment proofs). A test that fails vetting still runs, so the PR
shows what it does, but `test_vetted` is false and the merge policy never
auto-merges it.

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
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ido.fixes.paths import safe_join
from ido.prodfix.sandbox import (
    RunResult,
    SandboxConfig,
    SandboxUnavailable,
    run_sandboxed,
    safe_extract,
)
from ido.prodfix.testvet import vet_regression_test
from ido.proof.snapshot import make_read_only, remove_tree
from ido.proof.vet import RepoIndex

logger = logging.getLogger("ido.prodfix.prove")

Runner = Callable[[list[str], Path], RunResult]


@dataclass
class Proof:
    ran: bool = False
    failed_before: bool = False
    reproduces_error: bool = False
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

    @property
    def regression_proven(self) -> bool:
        return self.ran and self.failed_before and self.reproduces_error and self.passed_after

    def to_dict(self) -> dict:
        d = asdict(self)
        d["regression_proven"] = self.regression_proven
        for key in ("before_output", "after_output", "tests_output"):
            d[key] = d[key][-3000:]
        return d


def regression_command(test_path: str) -> list[str] | None:
    if test_path.endswith(".py"):
        return ["python", "-m", "pytest", "-q", "-p", "no:cacheprovider", test_path]
    if test_path.endswith((".js", ".mjs", ".cjs")):
        return ["node", "--test", test_path]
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


def _vet_on_both(code: str, *, test_path: str, fix_path: str, unfixed: Path, fixed: Path) -> str:
    """'' when the test passes vetting against the unfixed AND the patched tree.

    A fresh RepoIndex per tree, built from the copy the test runs in: never a
    cached index, so the patched tree's own content is what gets resolved."""
    for label, root in (("", unfixed), ("on the fixed tree: ", fixed)):
        problem = vet_regression_test(
            code, test_path=test_path, fix_path=fix_path, repo_modules=RepoIndex.from_root(root)
        )
        if problem:
            return label + problem
    return ""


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
) -> Proof:
    proof = Proof()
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
                test_code, test_path=test_path, fix_path=fix_path, unfixed=first, fixed=fixed
            )[:300]
            proof.test_vetted = not proof.vet_problem
            before = runner(cmd, first)
            proof.ran = True
            proof.isolation = before.isolation
            proof.before_output = before.output
            proof.failed_before = not before.passed and not before.timed_out
            short_type = error_type.rsplit(".", 1)[-1]
            proof.reproduces_error = bool(short_type) and short_type in before.output
            proof.steps.append(
                f"before fix: exit {before.returncode}" + (" (timeout)" if before.timed_out else "")
            )

            after = runner(cmd, fixed)  # its own copy: the before run never touched it
            proof.after_output = after.output
            proof.passed_after = after.passed
            proof.steps.append(
                f"after fix: exit {after.returncode}" + (" (timeout)" if after.timed_out else "")
            )

            if test_command:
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

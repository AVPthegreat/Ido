"""Prove a fix: the regression test must fail before it and pass after it.

Steps, each in the sandbox, on the repository at the fix base commit:
  1. add the generated test, run it on the UNFIXED code: it must fail, and its
     output must name the production error type (it reproduces THAT error,
     not an import error or a typo in the test)
  2. apply the fix, run the test again: it must pass
  3. if the repo configured a test command, run it on the fixed code
"""

from __future__ import annotations

import logging
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from ido.prodfix.sandbox import RunResult, SandboxUnavailable, run_sandboxed, safe_extract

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


def default_runner(*, timeout: int, memory_mb: int, require_netns: bool) -> Runner:
    def run(argv: list[str], cwd: Path) -> RunResult:
        return run_sandboxed(
            argv, cwd, timeout=timeout, memory_mb=memory_mb, require_netns=require_netns
        )

    return run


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
        root = Path(tmp) / "repo"
        root.mkdir()
        try:
            safe_extract(tarball, root)
        except (ValueError, OSError) as exc:
            proof.note = f"repository could not be unpacked: {exc}"[:300]
            return proof
        test_file = root / test_path
        test_file.parent.mkdir(parents=True, exist_ok=True)
        test_file.write_text(test_code, encoding="utf-8")
        try:
            before = runner(cmd, root)
            proof.ran = True
            proof.isolation = before.isolation
            proof.before_output = before.output
            proof.failed_before = not before.passed and not before.timed_out
            short_type = error_type.rsplit(".", 1)[-1]
            proof.reproduces_error = bool(short_type) and short_type in before.output
            proof.steps.append(
                f"before fix: exit {before.returncode}" + (" (timeout)" if before.timed_out else "")
            )

            (root / fix_path).write_text(fixed_content, encoding="utf-8")
            after = runner(cmd, root)
            proof.after_output = after.output
            proof.passed_after = after.passed
            proof.steps.append(
                f"after fix: exit {after.returncode}" + (" (timeout)" if after.timed_out else "")
            )

            if test_command:
                tests = runner(test_command, root)
                proof.tests_output = tests.output
                proof.existing_tests = "passed" if tests.passed else "failed"
                proof.steps.append(f"repo tests: exit {tests.returncode}")
        except SandboxUnavailable as exc:
            proof.ran = False
            proof.note = str(exc)
        except OSError as exc:  # the command does not exist, rlimit refused, ...
            proof.note = f"sandbox run failed: {exc}"[:300]
    return proof

"""Per-language test runners: where the test goes, how it runs, what it means.

A proof test always sits at the repository root of the head copy, so the
command Ido runs and the one-line command it posts are the same:

    python:      python -m pytest -q test_ido_proof_f_3k7qd.py
    javascript:  node --test ido_proof_f_3k7qd.test.mjs
    typescript:  node --experimental-strip-types --test ido_proof_f_3k7qd.test.mts

A run is classified from the machine-readable records our pytest plugin /
node reporter write (support/), never from free text alone:

  proven  at least one test FAILED in its body with the exception type the
          model said the bug raises (AssertionError by default), and no
          failure is an infrastructure error (import, syntax, name errors,
          missing files, blocked network, setup/fixture failures)
  passed  every test passed: the bug was not reproduced
  error   anything else (timeout, collection error, wrong exception, no test)
"""

from __future__ import annotations

import json
import re
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path

SUPPORT_DIR = Path(__file__).with_name("support")
PYTEST_PLUGIN = "ido_proof_pytest_plugin"
NODE_REPORTER = "ido_proof_node_reporter.mjs"
RESULT_FILE = "proof-result.jsonl"

LANGUAGE_OF_SUFFIX = {
    ".py": "python",
    ".js": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".mts": "typescript",
    ".cts": "typescript",
}

# failures that say the test is broken, not that the bug is real
PY_INFRA_ERRORS = frozenset(
    {
        "ImportError",
        "ModuleNotFoundError",
        "SyntaxError",
        "IndentationError",
        "TabError",
        "NameError",
        "UnboundLocalError",
        "FileNotFoundError",
        "PermissionError",
        "OSError",
        "ConnectionError",
        "ConnectionRefusedError",
        "TimeoutError",
        "MemoryError",
        "CollectionError",
    }
)
JS_INFRA_ERRORS = frozenset({"SyntaxError", "ReferenceError"})
JS_INFRA_CODES = frozenset(
    {
        "ERR_MODULE_NOT_FOUND",
        "MODULE_NOT_FOUND",
        "ERR_REQUIRE_ESM",
        "ERR_UNKNOWN_FILE_EXTENSION",
        "ERR_UNSUPPORTED_DIR_IMPORT",
        "ERR_IMPORT_ATTRIBUTE_MISSING",
        "ENOENT",
        "EACCES",
        "EPERM",
        "ECONNREFUSED",
        "ENOTFOUND",
    }
)


def language_for(path: str) -> str | None:
    return LANGUAGE_OF_SUFFIX.get(Path(path).suffix.lower())


def _slug(key: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", key.lower()).strip("_") or "finding"


def proof_filename(language: str, key: str) -> str:
    slug = _slug(key)
    if language == "python":
        return f"test_ido_proof_{slug}.py"
    if language == "typescript":
        return f"ido_proof_{slug}.test.mts"
    return f"ido_proof_{slug}.test.mjs"


def repro_command(language: str, filename: str) -> str:
    """The one line a developer runs from the repository root."""
    if language == "python":
        return f"python -m pytest -q {filename}"
    if language == "typescript":
        return f"node --experimental-strip-types --test {filename}"
    return f"node --test {filename}"


@dataclass
class RunRecord:
    test: str
    phase: str
    outcome: str  # passed | failed | skipped
    exc_type: str = ""
    code: str = ""
    message: str = ""


@dataclass
class Verdict:
    status: str  # proven | passed | error
    reason: str
    records: list[RunRecord] = field(default_factory=list)


def read_records(path: Path, limit: int = 200) -> list[RunRecord]:
    out: list[RunRecord] = []
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return out
    for line in lines[:limit]:
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        if not isinstance(raw, dict):
            continue
        out.append(
            RunRecord(
                test=str(raw.get("test", ""))[:200],
                phase=str(raw.get("phase", "")),
                outcome=str(raw.get("outcome", "")),
                exc_type=str(raw.get("exc_type", ""))[:80],
                code=str(raw.get("code", ""))[:80],
                message=str(raw.get("message", ""))[:300],
            )
        )
    return out


def _is_infra(language: str, rec: RunRecord) -> bool:
    if language == "python":
        if rec.exc_type in PY_INFRA_ERRORS:
            return True
        text = rec.message.lower()
        return "fixture" in text and "not found" in text
    return rec.exc_type in JS_INFRA_ERRORS or rec.code in JS_INFRA_CODES


def classify(
    language: str,
    records: list[RunRecord],
    *,
    expected_exception: str = "",
    timed_out: bool = False,
) -> Verdict:
    """Decide proven / passed / error from the run's test records."""
    if timed_out:
        return Verdict("error", "the test run hit the time limit", records)
    broken = [r for r in records if r.outcome == "failed" and r.phase != "call"]
    if broken:
        first = broken[0]
        return Verdict(
            "error",
            f"the test did not run ({first.phase} failed: {first.exc_type or first.code})",
            records,
        )
    calls = [r for r in records if r.phase == "call" and r.outcome in ("passed", "failed")]
    if not calls:
        return Verdict("error", "no test ran", records)
    failed = [r for r in calls if r.outcome == "failed"]
    if not failed:
        return Verdict("passed", "the test passed on the PR head: the bug was not reproduced")
    infra = [r for r in failed if _is_infra(language, r)]
    if infra:
        first = infra[0]
        label = first.exc_type or first.code
        if first.code and first.code not in label:
            label = f"{label} ({first.code})"
        return Verdict("error", f"the test failed for another reason: {label}", records)
    expected = (expected_exception or "AssertionError").strip()
    matching = [r for r in failed if r.exc_type == expected or r.code == expected]
    if not matching:
        got = ", ".join(sorted({r.exc_type or r.code for r in failed}))
        return Verdict(
            "error", f"the test failed with {got}, but the bug should raise {expected}", records
        )
    return Verdict(
        "proven", f"{len(matching)} test(s) fail on the PR head with {expected}", records
    )


# --- how to run each language ---------------------------------------------------


@dataclass
class RunSpec:
    argv: list[str]
    env: dict[str, str]
    ro: list[Path]  # extra read-only paths (interpreter, support files)


def _venv_paths(python: str) -> list[Path]:
    """Every directory an interpreter needs to read: its prefix and, for a
    venv, the base installation named in pyvenv.cfg."""
    exe = Path(python)
    paths = {exe.parent.parent, exe.resolve().parent.parent}
    cfg = exe.parent.parent / "pyvenv.cfg"
    try:
        for line in cfg.read_text(encoding="utf-8").splitlines():
            key, _, value = line.partition("=")
            if key.strip() == "home" and value.strip():
                paths.add(Path(value.strip()).resolve().parent)
    except OSError:
        pass
    if exe == Path(sys.executable):
        paths.update({Path(sys.prefix), Path(sys.base_prefix)})
    return sorted(paths)


def _base_env(scratch: str) -> dict[str, str]:
    return {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": scratch,
        "TMPDIR": scratch,
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
        "CI": "1",
    }


def python_spec(
    *, python: str, repo: str, filename: str, scratch: str, support: str, src_dir: bool = False
) -> RunSpec:
    """`src_dir`: the repository has a top-level src/ (put it on sys.path too)."""
    paths = [support, repo]
    if src_dir:
        paths.append(f"{repo.rstrip('/')}/src")
    env = {
        **_base_env(scratch),
        "PYTHONPATH": ":".join(paths),
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONHASHSEED": "0",
        "IDO_PROOF_RESULT": f"{scratch.rstrip('/')}/{RESULT_FILE}",
    }
    argv = [
        python,
        "-m",
        "pytest",
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        PYTEST_PLUGIN,
        "-o",
        "addopts=",
        "--rootdir",
        repo,
        filename,
    ]
    return RunSpec(argv=argv, env=env, ro=[Path(p) for p in _venv_paths(python)])


def node_spec(*, node: str, language: str, filename: str, scratch: str, support: str) -> RunSpec:
    reporter = "file://" + f"{support.rstrip('/')}/{NODE_REPORTER}"
    argv = [node]
    if language == "typescript":
        argv.append("--experimental-strip-types")
    argv += [
        "--test",
        "--test-reporter=spec",
        "--test-reporter-destination=stdout",
        f"--test-reporter={reporter}",
        f"--test-reporter-destination={scratch.rstrip('/')}/{RESULT_FILE}",
        filename,
    ]
    node_root = Path(node).resolve().parent.parent
    return RunSpec(argv=argv, env=_base_env(scratch), ro=[node_root])


def install_support(dest: Path) -> None:
    """Copy the plugin and reporter next to (not inside) the repo copy."""
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SUPPORT_DIR / f"{PYTEST_PLUGIN}.py", dest / f"{PYTEST_PLUGIN}.py")
    shutil.copy2(SUPPORT_DIR / NODE_REPORTER, dest / NODE_REPORTER)

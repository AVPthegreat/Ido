"""Per-language test runners: where the test goes, how it runs, what it means.

A proof test always sits at the repository root of the head copy. The test
command is the same everywhere:

    python:      python -m pytest -q test_ido_proof_f_3k7qd.py
    javascript:  node --test ido_proof_f_3k7qd.test.mjs
    typescript:  node --experimental-strip-types --test ido_proof_f_3k7qd.test.mts

Inside Ido's sandbox Python goes through Ido's own wrapper,
support/ido_proof_pytest_run.py, in isolated mode with the PR's conftest.py
and pytest config switched off. The command POSTED for maintainers
(posted_command) never runs the test bare on their machine: it wraps the
same test command in a throwaway container with no network, no capabilities
and the repository mounted read-only.

A run is classified from the machine-readable records our pytest wrapper /
node reporter write to an Ido-owned result channel (support/), never from
free text alone, and they must agree with the runner's exit code:

  proven  at least one test FAILED in its body with the exception type the
          model said the bug raises (AssertionError by default; any other
          exception must come from a stack frame in the finding's file),
          the runner exited 1, and no failure is an infrastructure error
          (import, syntax, name errors, missing files, blocked network,
          setup/fixture failures)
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
PYTEST_RUNNER = "ido_proof_pytest_run.py"
NODE_RUNNER = "ido_proof_node_run.mjs"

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


# images for the posted command (config: IDO_PROOF_POSTED_IMAGE_PYTHON / _NODE).
# No public image ships pytest, so the Python default is a local tag the
# maintainer builds once with PYTHON_IMAGE_BUILD (shown in the comment).
DEFAULT_POSTED_IMAGE_PYTHON = "ido-proof-python:3.12"
DEFAULT_POSTED_IMAGE_NODE = "node:22-alpine"
PYTHON_IMAGE_BUILD = (
    "printf 'FROM python:3.12-slim\\nRUN pip install --no-cache-dir pytest\\n' "
    f"| docker build -t {DEFAULT_POSTED_IMAGE_PYTHON} -"
)
POSTED_COMMAND_PREFIX = (
    "docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges "
    '-v "$PWD":/src:ro -w /src '
)
_IMAGE_RE = re.compile(r"[a-z0-9][a-z0-9._/:@-]{0,199}")
_FILENAME_RE = re.compile(r"[A-Za-z0-9_.-]{1,120}")


def _image_or(image: str, default: str) -> str:
    image = image.strip()
    return image if _IMAGE_RE.fullmatch(image) and ".." not in image else default


# The posted Python run, mirroring Ido's own wrapper (support/ido_proof_pytest_run.py):
# `-I` (isolated: no PYTHON* variables, no user site, neither the cwd nor /src
# first on sys.path), pytest imported BEFORE the repository is on sys.path, the
# repository APPENDED after the stdlib and site-packages, and the PR's
# conftest.py, pytest.ini / pyproject addopts and plugins switched off.
_PY_POSTED_ENV = "-e PYTEST_DISABLE_PLUGIN_AUTOLOAD=1"
_PY_POSTED_RUN = (
    'python -I -B -c \'import sys, pytest; sys.path += ["/src", "/src/src"]; '
    'sys.exit(pytest.main(["-q", "-p", "no:cacheprovider", "--noconftest", '
    '"-c", "/dev/null", "-o", "addopts=", "--import-mode=append", '
    '"--rootdir=/src", "--confcutdir=/src", "{filename}"]))\''
)
# top-level names in the head tree (root or src/) that could stand in for the
# runner, its plugins or interpreter start-up: with any of them no command is
# posted at all (the test still runs in Ido's sandbox; defence in depth on top
# of -I and the appended path)
POSTED_COMMAND_BLOCKERS = frozenset(
    {
        "pytest",
        "_pytest",
        "pluggy",
        "iniconfig",
        "packaging",
        "py",
        "exceptiongroup",
        "tomli",
        "conftest",
        "sitecustomize",
        "usercustomize",
    }
)


# what Python could import or run at start-up (pytest.ini / setup.cfg are not:
# `-c /dev/null` ignores them)
_IMPORTABLE_SUFFIXES = frozenset({".py", ".pyc", ".pyo", ".so", ".pyd", ".pth", ".zip", ".egg"})


def posted_command_blockers(repo: Path) -> list[str]:
    """Entries of the head tree (root and src/) that stop the Python command
    from being posted: pytest / _pytest / pluggy (and pytest's other
    dependencies), conftest.py, sitecustomize, usercustomize, as a module, a
    package, bytecode or an extension."""
    found: list[str] = []
    for base in (repo, repo / "src"):
        try:
            entries = sorted(base.iterdir())
        except OSError:
            continue
        for entry in entries:
            stem, dot, _ = entry.name.partition(".")
            importable = not dot or entry.suffix in _IMPORTABLE_SUFFIXES or entry.is_dir()
            if stem in POSTED_COMMAND_BLOCKERS and importable:
                found.append(entry.relative_to(repo).as_posix())
    return found


def posted_command(
    language: str,
    filename: str,
    *,
    image_python: str = DEFAULT_POSTED_IMAGE_PYTHON,
    image_node: str = DEFAULT_POSTED_IMAGE_NODE,
) -> str:
    """The one line posted for maintainers: the test in a throwaway container
    (--rm, --network none, all capabilities dropped, no-new-privileges, the
    repository mounted read-only, no .pyc / pytest cache written), never the
    bare test command. An image name that is not a plain reference falls back
    to the default; a file name that is not plain is refused.

    Python runs the image's pytest in isolated mode with the repository
    appended to sys.path (never `python -m pytest`, which puts /src first so
    a PR's pytest.py would replace pytest), and with `-c /dev/null
    --noconftest -p no:cacheprovider` so no repository pytest settings apply.
    The caller must not post it when posted_command_blockers() finds anything."""
    if not _FILENAME_RE.fullmatch(filename) or filename.startswith("-"):
        raise ValueError(f"not a plain proof file name: {filename!r}")
    if language == "python":
        image = _image_or(image_python, DEFAULT_POSTED_IMAGE_PYTHON)
        run = _PY_POSTED_RUN.format(filename=filename)
        return f"{POSTED_COMMAND_PREFIX}{_PY_POSTED_ENV} {image} {run}"
    image = _image_or(image_node, DEFAULT_POSTED_IMAGE_NODE)
    return f"{POSTED_COMMAND_PREFIX}{image} {repro_command(language, filename)}"


def is_contained_command(command: str) -> bool:
    """True only for a command posted_command makes, byte for byte (the poster
    shows nothing else, so a stale or edited command is never posted)."""
    if not command.startswith(POSTED_COMMAND_PREFIX):
        return False
    rest = command[len(POSTED_COMMAND_PREFIX) :]
    python = rest.startswith(_PY_POSTED_ENV + " ")
    if python:
        rest = rest[len(_PY_POSTED_ENV) + 1 :]
    image, _, _ = rest.partition(" ")
    if not _IMAGE_RE.fullmatch(image) or ".." in image:
        return False
    if python:
        m = re.search(r'"([A-Za-z0-9_.-]{1,120})"\]\)\)\'$', command)
        candidates = [("python", m.group(1))] if m else []
    else:
        name = command.rsplit(" ", 1)[-1]
        candidates = [("javascript", name), ("typescript", name)]
    for language, filename in candidates:
        try:
            if command == posted_command(language, filename, image_python=image, image_node=image):
                return True
        except ValueError:
            continue
    return False


@dataclass(frozen=True)
class StackFrame:
    """One frame of a failure's stack: absolute file (or a runtime-internal
    name such as node:internal/...), 1-based line, function name."""

    file: str
    line: int
    function: str = ""


@dataclass
class RunRecord:
    test: str
    phase: str
    outcome: str  # passed | failed | skipped
    exc_type: str = ""
    code: str = ""
    message: str = ""
    frames: list[str] = field(default_factory=list)  # files on the failure's stack
    exc_qualname: str = ""  # python: module.QualName of the exception type
    # the failure's stack with lines and function names, INNERMOST FIRST for
    # both runners (V8 order; the pytest wrapper reverses Python's)
    stack: list[StackFrame] = field(default_factory=list)
    xfail: bool = False  # pytest xfail / xpass, node:test todo


@dataclass
class Verdict:
    status: str  # proven | passed | error
    reason: str
    records: list[RunRecord] = field(default_factory=list)


def parse_records(text: str, limit: int = 200, *, nonce: str = "") -> list[RunRecord]:
    """Records from the runner's result channel (JSON lines; others ignored).

    nonce: the run's random nonce (SandboxResult.nonce); when given, a record
    that does not carry it was not written by Ido's runner and is dropped."""
    out: list[RunRecord] = []
    for line in text.splitlines()[:limit]:
        try:
            raw = json.loads(line)
        except ValueError:
            continue
        if not isinstance(raw, dict) or "exit" in raw:
            continue
        if nonce and raw.get("nonce") != nonce:
            continue
        frames = raw.get("frames") or []
        out.append(
            RunRecord(
                test=str(raw.get("test", ""))[:200],
                phase=str(raw.get("phase", "")),
                outcome=str(raw.get("outcome", "")),
                exc_type=str(raw.get("exc_type", ""))[:80],
                code=str(raw.get("code", ""))[:80],
                message=str(raw.get("message", ""))[:300],
                frames=[str(f)[:300] for f in frames[:30]] if isinstance(frames, list) else [],
                exc_qualname=str(raw.get("exc_qualname", ""))[:200],
                stack=_stack(raw.get("stack")),
                xfail=raw.get("xfail") is True,
            )
        )
    return out


def _stack(raw: object) -> list[StackFrame]:
    if not isinstance(raw, list):
        return []
    out: list[StackFrame] = []
    for item in raw[:30]:
        if not isinstance(item, dict):
            continue
        try:
            line = int(item.get("line") or 0)
        except (TypeError, ValueError):
            line = 0
        out.append(
            StackFrame(
                file=str(item.get("file", ""))[:300],
                line=line,
                function=str(item.get("function", ""))[:200],
            )
        )
    return out


def has_frame_in(rec: RunRecord, rel_path: str) -> bool:
    """The failure's stack passes through the repository file rel_path."""
    want = "/" + rel_path.strip("/")
    return any(f.endswith(want) or f == rel_path for f in rec.frames)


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
    returncode: int | None = None,
    finding_file: str = "",
) -> Verdict:
    """Decide proven / passed / error from the run's test records.

    returncode (when given) must agree with the records: 1 for a failing run,
    0 for a passing one. finding_file (when given): an expected exception
    other than AssertionError only counts if its stack passes through it,
    so a test that raises the exception itself proves nothing.
    """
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
        if returncode not in (None, 0):
            return Verdict("error", f"the tests passed but the runner exited {returncode}", records)
        return Verdict("passed", "the test passed: the bug was not reproduced", records)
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
    if expected != "AssertionError" and finding_file:
        matching = [r for r in matching if has_frame_in(r, finding_file)]
        if not matching:
            return Verdict(
                "error",
                f"{expected} was not raised from {finding_file} (no stack frame there)",
                records,
            )
    if returncode not in (None, 1):
        return Verdict("error", f"a test failed but the runner exited {returncode}", records)
    return Verdict("proven", f"{len(matching)} test(s) fail with {expected}", records)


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
    """`src_dir`: the repository has a top-level src/ (put it on sys.path too).

    The run goes through Ido's wrapper in isolated mode (-I): the repo is
    appended AFTER the stdlib on sys.path, and the PR's conftest.py and
    pytest settings are switched off (--noconftest -c /dev/null)."""
    paths = ["--path", repo]
    if src_dir:
        paths += ["--path", f"{repo.rstrip('/')}/src"]
    env = {
        **_base_env(scratch),
        "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
    }
    argv = [
        python,
        "-I",
        "-B",
        f"{support.rstrip('/')}/{PYTEST_RUNNER}",
        *paths,
        "--",
        "-q",
        "-p",
        "no:cacheprovider",
        "--noconftest",
        "-c",
        "/dev/null",
        "-o",
        "addopts=",
        "--import-mode=append",
        "--rootdir",
        repo,
        "--confcutdir",  # else collection starts at / (the common root with /dev/null)
        repo,
        filename,
    ]
    return RunSpec(argv=argv, env=env, ro=[Path(p) for p in _venv_paths(python)])


def node_spec(*, node: str, language: str, filename: str, scratch: str, support: str) -> RunSpec:
    """Ido's runner (support/ido_proof_node_run.mjs) instead of `node --test`:
    same behaviour, but Ido's code owns the runner process and moves the
    result channel and nonce out of the test processes' reach first."""
    argv = [node]
    if language == "typescript":
        argv.append("--experimental-strip-types")  # inherited by the test process
    argv += [f"{support.rstrip('/')}/{NODE_RUNNER}", filename]
    node_root = Path(node).resolve().parent.parent
    return RunSpec(argv=argv, env=_base_env(scratch), ro=[node_root])


def install_support(dest: Path) -> None:
    """Copy the pytest wrapper and node runner next to (not inside) the repo copy."""
    dest.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SUPPORT_DIR / PYTEST_RUNNER, dest / PYTEST_RUNNER)
    shutil.copy2(SUPPORT_DIR / NODE_RUNNER, dest / NODE_RUNNER)

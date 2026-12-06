"""Merge policy: a fix PR is ALWAYS opened; auto-merge only when every gate holds.

Gates (all must pass; docs/prodfix.md "Merge policy"). Each is a HARD gate:
no score, however high, can make up for one that fails.

  kill_switch_off      the live kill switch (database, ido.prodfix.killswitch)
                       and the env hard-off IDO_PRODFIX_KILL_SWITCH are off;
                       read on every merge decision
  repo_opted_in        `.ido.yml` prodfix.auto_merge: true on the default branch
  language_auto_merge_allowed
                       the fix AND its regression test are Python (.py).
                       A JavaScript / TypeScript fix still gets a PR with its
                       proof result, but never auto-merges, whatever the
                       confidence: a V8 stack is text (err.stack) that the
                       test itself can shape, so the crash-site binding of a
                       JS reproduction cannot be made unforgeable
                       (language_problem)
  trusted_origin       the error was delivered through the endpoint and its
                       signature checked out with the repository's own key,
                       AND it comes from a known server-side SDK / platform.
                       A browser or mobile Sentry DSN is public: anyone can
                       send any frames through it, so such fixes (and
                       errors with no server-side platform) open a PR only
  release_verified     the error's release is a commit that exists and is an
                       ancestor of (or equal to) the default branch head
  frames_verified      every application frame Ido examined is a file:line
                       that exists at that release
  release_fresh        the release is at most IDO_PRODFIX_RELEASE_MAX_BEHIND
                       (default 50) commits behind the default branch head,
                       and every mapped frame file is byte-identical at the
                       release and at the head (else the frames describe
                       code that is no longer there)
  regression_proven    the regression test ran, FAILED on the unfixed code
                       with the production error type in its output and
                       PASSED on the patched code (each on its own fresh
                       copy; ido.prodfix.prove). Recomputed from the stored
                       steps, also at merge time; a hard gate on top of its
                       0.40 confidence weight, so lowering the threshold can
                       never merge an unproven fix
  test_vetted          the regression test passed dd-proof's allowlist and
                       does not read the fixed file's source
                       (ido.prodfix.testvet)
  confidence           score >= IDO_PRODFIX_AUTO_MERGE_THRESHOLD (default 0.90)
  fix_in_stack_frames  the fixed file is one of the files the production
                       stack trace mapped to
  source_files_only    every touched path (fix AND test) is an application
                       source file: an allowlisted extension, and not a
                       script, build file, CI file, hook, dotfile, package
                       manifest, lockfile or test-runner config, and its
                       module name shadows no standard or installed module
                       (ido.prodfix.testpaths; auto_merge_path_problem)
  fix_not_in_tests     the FIXED file is not under tests/, test/, spec/,
                       __tests__/, fixtures/ (or similar) and is not named
                       like a test: a "fix" there changes what CI checks,
                       not the production code (fix_target_problem)
  no_risky_paths       no touched path matches the risky globs
  no_sensitive_constructs
                       the fix changes lines INSIDE function bodies only
                       (Python: verified on the syntax trees, signature,
                       decorators and defaults unchanged; JS / TS: a
                       conservative brace scanner; other languages: never),
                       no import, decorator or module-level UPPER_CASE
                       assignment, and no changed line adds __import__,
                       importlib, exec, eval, compile, setattr, a getattr
                       with a non-literal name, os.environ, subprocess,
                       socket, ... (patch_construct_problems,
                       ido.prodfix.scope)
  diff_small           fix changed lines + regression test lines
                       <= IDO_PRODFIX_AUTO_MERGE_MAX_DIFF_LINES
  base_matches_deploy  the fixed file is the same at the deployed sha and at
                       the fix base (otherwise the proof ran on other code)
  required_checks      the repository names its required CI checks (.ido.yml
                       prodfix.required_checks and/or branch protection);
                       none named = never auto-merged
  ci_green             every required check on the fix PR head concluded
                       "success" (skipped / neutral are NOT a pass); checked
                       by the merge check, and again right before merging.
                       A check run counts only when the GitHub App that made
                       it is an expected one (IDO_PRODFIX_REQUIRED_CHECK_APPS
                       or .ido.yml prodfix.required_check_apps: app slugs or
                       numeric app ids, default github-actions); a commit
                       status counts only when its creator login is listed.
                       Any app with checks:write can post a run named "ci":
                       same-name results from other apps are ignored.
  pr_untouched         the PR is open and its head is still Ido's own commit
                       (checked at merge time; the merge call is pinned to
                       that sha, so GitHub rejects a head that moved)
"""

from __future__ import annotations

import ast
import re
from dataclasses import asdict, dataclass
from pathlib import PurePosixPath

from ido.prodfix.scope import scope_problems
from ido.prodfix.testpaths import shadowing_problem

# only "success" counts: a skipped or neutral required check did not run the tests
SUCCESS_CONCLUSIONS = frozenset({"success"})

# application source extensions Ido may auto-merge; everything else (shell,
# YAML, JSON, TOML, lockfiles, Dockerfile, Makefile, ...) needs a human
AUTO_MERGE_SUFFIXES = frozenset(
    {".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".go", ".java", ".rb", ".php", ".rs"}
)
# directories whose files run as tooling, at build time or in CI, not as the app
TOOLING_DIRS = frozenset(
    {
        "scripts",
        "script",
        "bin",
        "ci",
        "hooks",
        "githooks",
        "build",
        "deploy",
        "infra",
        "docker",
        "vendor",
        "node_modules",
        "third_party",
        "tools",
    }
)
# source-suffixed files that are really build / packaging / test-runner config
TOOLING_FILES = frozenset(
    {
        "setup.py",
        "conftest.py",
        "noxfile.py",
        "fabfile.py",
        "tasks.py",
        "manage.py",
        "sitecustomize.py",
        "usercustomize.py",
        "build.rs",
        "gulpfile.js",
        "gruntfile.js",
        "jakefile.js",
        "rakefile.rb",
    }
)
_CONFIG_MARKERS = (".config.", ".conf.", "rc.js", "rc.cjs", "rc.mjs", "rc.ts")


# the only languages whose fixes may auto-merge: the crash-site binding reads
# Python tracebacks from the interpreter's own frame objects, which a test
# cannot rewrite. V8 builds err.stack as text (message first), so a JS test
# can shape what looks like its crash frame (docs/prodfix.md)
AUTO_MERGE_LANGUAGE_SUFFIXES = frozenset({".py"})


def language_problem(paths: list[str] | tuple[str, ...]) -> str | None:
    """Why these touched paths (fix, test) may not auto-merge on language, or None."""
    if not paths:
        return "no touched paths: the language was not checked"
    allowed = AUTO_MERGE_LANGUAGE_SUFFIXES
    # case-sensitive, as the regression runner and the crash-site binding
    # are: "x.PY" is not run as Python, so it must not merge as Python
    others = [p for p in paths if PurePosixPath(p).suffix not in allowed]
    if others:
        return (
            "auto-merge is Python only; "
            + ", ".join(others[:3])
            + " is not Python (a PR with its proof result, a human decides)"
        )
    return None


def auto_merge_path_problem(path: str) -> str | None:
    """Why Ido must never auto-merge a change to `path`, or None."""
    p = PurePosixPath(path)
    parts = [x.lower() for x in p.parts]
    if not parts:
        return "empty path"
    if any(x.startswith(".") for x in parts):
        return f"{path} is a dotfile or under a dot-directory (CI, hooks, tool config)"
    if any(x in TOOLING_DIRS for x in parts[:-1]):
        return f"{path} is under a tooling directory"
    name = parts[-1]
    suffix = PurePosixPath(name).suffix
    if suffix not in AUTO_MERGE_SUFFIXES:
        return f"{path} is not an application source file ({suffix or 'no extension'})"
    if name in TOOLING_FILES or any(m in name for m in _CONFIG_MARKERS):
        return f"{path} is a build, packaging or test-runner file"
    return shadowing_problem(path)


# directories whose files are tests, test data or test doubles: a fix there
# changes what CI checks, never the production code that crashed
TEST_TREE_DIRS = frozenset(
    {
        "tests",
        "test",
        "spec",
        "specs",
        "__tests__",
        "__mocks__",
        "__fixtures__",
        "fixtures",
        "fixture",
        "testdata",
        "test_data",
        "testing",
        "e2e",
        "cypress",
    }
)
_TEST_NAME = re.compile(
    r"^(test_.+\.py|.+_test\.(py|go|rb)|.+[._](test|spec)\.(m|c)?(js|ts)x?|.+_spec\.rb)$"
)


def fix_target_problem(path: str) -> str | None:
    """Why the FIXED file may not be auto-merged because it is test code, or None.

    Regression tests themselves live under a tests directory (that is
    required); this applies only to the file the fix changes."""
    parts = [x.lower() for x in PurePosixPath(path).parts]
    if not parts:
        return "empty path"
    hit = next((x for x in parts[:-1] if x in TEST_TREE_DIRS), None)
    if hit:
        return f"the fix changes {path}, under a test / fixture directory ({hit}/)"
    if _TEST_NAME.match(parts[-1]):
        return f"the fix changes {path}, which is named like a test"
    return None


# --- constructs a fix may change only with a human merge --------------------------

_UPPER_ASSIGN = re.compile(
    r"^(?:export\s+)?(?:(?:const|let|var|static|final|public|private)\s+)*"
    r"[A-Z][A-Z0-9_]*\s*(?::[^=]*)?(?:[-+*/|&]?=)(?!=)"
)
_IMPORT_LINE = re.compile(
    r"^(?:import\s|from\s+\S+\s+import\b|export\s.*\bfrom\s|export\s+\*|"
    r"use\s+[\w\\:]|require(?:_once)?\b|include(?:_once)?\b|#\s*include\b)"
)
_REQUIRE_CALL = re.compile(r"\b(?:require|import)\s*\(")


def _changed_lines(patch: str) -> list[str]:
    out: list[str] = []
    for line in patch.splitlines():
        if line.startswith(("+++", "---")):
            continue
        if line.startswith(("+", "-")):
            out.append(line[1:])
    return out


def _line_problems(patch: str, path: str) -> set[str]:
    found: set[str] = set()
    ruby = path.lower().endswith(".rb")  # "@x = 1" is an instance variable there
    for text in _changed_lines(patch):
        stripped = text.strip()
        if not stripped:
            continue
        if not ruby and stripped.startswith("@"):
            found.add("a decorator")
        if _IMPORT_LINE.match(stripped) or _REQUIRE_CALL.search(stripped):
            found.add("an import")
        if text == text.lstrip() and _UPPER_ASSIGN.match(text):
            found.add("a module-level UPPER_CASE assignment")
    return found


def _py_shape(tree: ast.Module) -> tuple[list[str], list[str], list[str]]:
    """(imports, module-level UPPER_CASE assignments, decorators), position-free."""
    imports = sorted(
        ast.dump(n) for n in ast.walk(tree) if isinstance(n, ast.Import | ast.ImportFrom)
    )
    consts: list[str] = []
    for node in tree.body:
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = list(node.targets)
        elif isinstance(node, ast.AnnAssign | ast.AugAssign):
            targets = [node.target]
        names = [n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name)]
        if any(n.isupper() for n in names):
            consts.append(ast.dump(node))
    decorators = sorted(
        f"{n.name}:{[ast.dump(d) for d in n.decorator_list]}"
        for n in ast.walk(tree)
        if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) and n.decorator_list
    )
    return imports, sorted(consts), decorators


def patch_construct_problems(
    patch: str, path: str = "", before: str | None = None, after: str | None = None
) -> list[str]:
    """What the fix changes that needs a human. Empty list = none.

    Every check refuses on its own:
      - the changed lines of the patch (any language): imports, decorators,
        module-level UPPER_CASE assignments;
      - for Python, a comparison of the two syntax trees (a multi-line
        import, a constant whose continuation line is the only one changed);
      - the function-scope check (ido.prodfix.scope): auto-merge only when
        every changed line is inside a function body (Python by syntax
        tree, JS / TS by a conservative brace scanner, other languages
        never), and no changed line adds a dangerous construct
        (`__import__`, `importlib`, `exec`, `eval`, `setattr`,
        `os.environ`, `subprocess`, `socket`, ...). Without the file
        before and after the fix there is nothing to verify: refused."""
    found = _line_problems(patch, path)
    if path.lower().endswith(".py") and before is not None and after is not None:
        try:
            old, new = _py_shape(ast.parse(before)), _py_shape(ast.parse(after))
        except (SyntaxError, ValueError):
            old = new = ([], [], [])
        if old[0] != new[0]:
            found.add("an import")
        if old[1] != new[1]:
            found.add("a module-level UPPER_CASE assignment")
        if old[2] != new[2]:
            found.add("a decorator")
    lines = [f"the fix changes {what}" for what in sorted(found)]
    return lines + [p for p in scope_problems(path, before, after) if p not in lines]


@dataclass(frozen=True)
class Gate:
    name: str
    ok: bool
    detail: str

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass(frozen=True)
class StaticFacts:
    kill_switch: bool
    kill_switch_detail: str
    opted_in: bool
    confidence: float
    threshold: float
    frames_only: bool
    path_problems: tuple[str, ...]
    risky_paths: tuple[str, ...]
    changed_lines: int
    max_diff_lines: int
    base_matches_deploy: bool
    required_checks: tuple[str, ...]
    # trust in the error itself (item: client-side sources, forged frames)
    trusted_origin: bool = False
    origin_detail: str = ""
    release_verified: bool = False
    release_detail: str = ""
    frames_verified: bool = False
    frames_detail: str = ""
    test_vetted: bool = False
    vet_detail: str = ""
    regression_proven: bool = False
    proven_detail: str = ""
    # third review: stale releases, test-tree targets, sensitive constructs
    release_fresh: bool = False
    fresh_detail: str = ""
    fix_target_problem: str | None = "the fix target was not checked"
    constructs_checked: bool = False
    construct_problems: tuple[str, ...] = ()
    # fix 9: auto-merge is Python only (fail closed when not checked)
    language_problem: str | None = "the language was not checked"


def static_gates(f: StaticFacts) -> list[Gate]:
    """Every gate that can be decided before CI runs."""
    return [
        Gate(
            "kill_switch_off",
            not f.kill_switch,
            (f.kill_switch_detail or "auto-merge is disabled (kill switch)")
            if f.kill_switch
            else "off",
        ),
        Gate(
            "repo_opted_in",
            f.opted_in,
            "opted in" if f.opted_in else "repository has not set prodfix.auto_merge: true",
        ),
        Gate(
            "language_auto_merge_allowed",
            f.language_problem is None,
            f.language_problem or "Python fix and test",
        ),
        Gate(
            "trusted_origin",
            f.trusted_origin,
            f.origin_detail or ("trusted" if f.trusted_origin else "untrusted origin"),
        ),
        Gate(
            "release_verified",
            f.release_verified,
            f.release_detail or ("verified" if f.release_verified else "release not verified"),
        ),
        Gate(
            "frames_verified",
            f.frames_verified,
            f.frames_detail or ("verified" if f.frames_verified else "frames not verified"),
        ),
        Gate(
            "release_fresh",
            f.release_fresh,
            f.fresh_detail or ("fresh" if f.release_fresh else "release freshness not checked"),
        ),
        Gate(
            "regression_proven",
            f.regression_proven,
            f.proven_detail
            or ("failed before, passed after" if f.regression_proven else "not proven"),
        ),
        Gate(
            "test_vetted",
            f.test_vetted,
            f.vet_detail or ("vetted" if f.test_vetted else "the test was not vetted"),
        ),
        Gate(
            "confidence",
            f.confidence >= f.threshold,
            f"{f.confidence:.2f} vs threshold {f.threshold:.2f}",
        ),
        Gate(
            "fix_in_stack_frames",
            f.frames_only,
            "the fixed file is in the mapped stack trace"
            if f.frames_only
            else "the fix touches a file that is not in the production stack trace",
        ),
        Gate(
            "source_files_only",
            not f.path_problems,
            "application source files only" if not f.path_problems else "; ".join(f.path_problems),
        ),
        Gate(
            "fix_not_in_tests",
            f.fix_target_problem is None,
            f.fix_target_problem or "the fixed file is application code, not a test",
        ),
        Gate(
            "no_risky_paths",
            not f.risky_paths,
            "none" if not f.risky_paths else "touches " + ", ".join(f.risky_paths),
        ),
        Gate(
            "no_sensitive_constructs",
            f.constructs_checked and not f.construct_problems,
            "; ".join(f.construct_problems)
            if f.construct_problems
            else "only lines inside function bodies changed; no import, decorator, "
            "constant or dangerous construct"
            if f.constructs_checked
            else "the patch was not checked for imports, decorators and constants",
        ),
        Gate(
            "diff_small",
            f.changed_lines <= f.max_diff_lines,
            f"{f.changed_lines} changed lines (fix + test) vs limit {f.max_diff_lines}",
        ),
        Gate(
            "base_matches_deploy",
            f.base_matches_deploy,
            "same file at deploy and at fix base"
            if f.base_matches_deploy
            else "the file changed since the deployed commit",
        ),
        Gate(
            "required_checks",
            bool(f.required_checks),
            "required: " + ", ".join(f.required_checks)
            if f.required_checks
            else "no required CI checks are configured (prodfix.required_checks or branch "
            "protection): never auto-merged",
        ),
    ]


@dataclass(frozen=True)
class CiState:
    state: str  # green | pending | red | none
    detail: str


def _run_app_ok(run: dict, apps: frozenset[str]) -> bool:
    app = run.get("app")
    if not isinstance(app, dict):
        return False
    slug = str(app.get("slug") or "").lower()
    app_id = str(app.get("id") or "")
    return bool((slug and slug in apps) or (app_id and app_id in apps))


def _status_creator_ok(status: dict, apps: frozenset[str]) -> bool:
    creator = status.get("creator")
    login = str(creator.get("login") or "").lower() if isinstance(creator, dict) else ""
    return bool(login) and login in apps


def ci_state(
    runs: list[dict],
    statuses: list[dict],
    required: list[str],
    apps: frozenset[str] | set[str] = frozenset({"github-actions"}),
) -> CiState:
    """Fold check runs + commit statuses into one state for the REQUIRED names.

    Only the named checks count; one not reported yet is pending. No names =
    `none`, which is never green. A required check that completed with any
    conclusion but "success" (also skipped / neutral) is a failure.

    `apps`: the expected producers (lower-case app slugs, numeric app ids,
    or commit-status creator logins). A run or status from anyone else is
    ignored, even when its name matches: it cannot turn a check green, and
    it cannot turn one red either (the expected app's own result decides).
    """
    allowed = frozenset(a.strip().lower() for a in apps if a and a.strip())
    results: dict[str, str] = {}
    for run in runs:
        if not _run_app_ok(run, allowed):
            continue
        name = str(run.get("name") or "")
        if run.get("status") != "completed":
            res = "pending"
        elif run.get("conclusion") in SUCCESS_CONCLUSIONS:
            res = "pass"
        else:
            res = "fail:" + str(run.get("conclusion") or "unknown")
        # several runs of one name (re-runs): any failure or pending wins
        prev = results.get(name)
        results[name] = res if prev in (None, "pass") else prev
    for st in statuses:
        if not _status_creator_ok(st, allowed):
            continue
        name = str(st.get("context") or "")
        state = st.get("state")
        res = "pass" if state == "success" else "pending" if state == "pending" else f"fail:{state}"
        prev = results.get(name)
        results[name] = res if prev in (None, "pass") else prev

    names = sorted({n for n in required if n})
    if not names:
        return CiState("none", "no required CI checks are configured")
    failed = [f"{n} ({results[n][5:]})" for n in names if results.get(n, "").startswith("fail")]
    pending = [n for n in names if results.get(n) in (None, "pending")]
    if failed:
        return CiState("red", "failed: " + ", ".join(failed))
    if pending:
        return CiState("pending", "waiting for: " + ", ".join(pending))
    return CiState("green", "passed: " + ", ".join(names))

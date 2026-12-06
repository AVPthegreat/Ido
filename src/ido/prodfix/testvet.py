"""Vet a production fix's regression test before its proof can count.

The fix model writes the regression test, and it read untrusted input (the
production error's message and frames, the repository's code). The sandbox
contains what the test can DO; this module decides whether its result may
count towards an auto-merge. A test that fails vetting still runs (the PR
shows its output) but the `test_vetted` merge gate blocks: a human decides.

Two layers:

1. dd-proof's allowlist (ido.proof.vet.vet_test_code): only allowlisted
   imports, names and attributes; no open / eval / getattr / dunders /
   process, file or environment access, for Python and JavaScript alike.

2. The test must exercise the fix's BEHAVIOUR, not read its SOURCE. A test
   that asserts on the fixed file's text ("the line `if not orders` is
   there") fails before and passes after any edit, so it proves nothing.
   Refused on top of the allowlist:
     - any string literal naming the fixed file (its path, its file name)
       outside a JavaScript import specifier;
     - source / file introspection reached through any object:
       getsource*, getfile, findsource, linecache, tokenize, importlib,
       read / readline(s), get_data / get_source, co_filename, open
       (Python, also as `somemodule.open`), toString / toSource,
       String(...), [].join, template `${...}` interpolation, `+` next to
       a string, and loose `==` / `!=` (each can turn a function into its
       source text) in JavaScript.
   (`__file__`, `__loader__`, `__spec__` and every other dunder are already
   refused by layer 1.)

Residual risk (docs/prodfix.md "Threat model"): a repository module may
itself expose its own source (a helper that returns `inspect.getsource`);
the test only reaches it through the repository's code, which is reviewed
by the independent verifier and shown on the PR.
"""

from __future__ import annotations

import ast
import posixpath
import re
from pathlib import PurePosixPath

from ido.proof.vet import JsVetError, RepoIndex, tokenize_js, vet_test_code

PY_SOURCE_ATTRS = frozenset(
    {
        "getsource",
        "getsourcelines",
        "getsourcefile",
        "getfile",
        "getmodule",
        "findsource",
        "getcomments",
        "linecache",
        "getline",
        "getlines",
        "tokenize",
        "importlib",
        "resources",
        "files",
        "as_file",
        "read",
        "readline",
        "readlines",
        "get_data",
        "get_source",
        "get_code",
        "get_filename",
        "co_filename",
        "f_code",
        "f_globals",
        "tb_frame",
        "gi_code",
        "cr_code",
        "open",
        "fileinput",
        "zipfile",
        "tarfile",
        "gzip",
        "bz2",
        "lzma",
        "dis",
        "ast",
        "source",
        "origin",
    }
)
# as a bare name too (generic words like read / files / source stay usable
# as local variable names; as attributes they are refused above)
PY_SOURCE_NAMES = PY_SOURCE_ATTRS - {
    "read",
    "readline",
    "readlines",
    "files",
    "source",
    "origin",
    "resources",
    "ast",
    "dis",
}
JS_SOURCE_IDENTS = frozenset(
    {"toString", "toSource", "toLocaleString", "String", "join", "concat", "raw", "stack"}
)
_JS_PARENT_SPEC = re.compile(r"""(['"])((?:\.\./)+[A-Za-z0-9_@+\-./]+)\1""")


def _language(test_path: str) -> str:
    return "python" if test_path.endswith(".py") else "javascript"


def _names_fix(value: str, fix_path: str) -> bool:
    low = value.lower()
    name = PurePosixPath(fix_path).name.lower()
    return fix_path.lower() in low or (bool(name) and name in low)


def _python_reads_source(code: str, fix_path: str) -> str:
    try:
        tree = ast.parse(code)
    except SyntaxError:
        return "the test is not valid Python"
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and node.attr in PY_SOURCE_ATTRS:
            return f"the test uses .{node.attr} (reads source or files)"
        if isinstance(node, ast.Name) and node.id in PY_SOURCE_NAMES:
            return f"the test uses {node.id} (reads source or files)"
        if isinstance(node, ast.alias) and node.name.split(".")[-1] in PY_SOURCE_ATTRS:
            return f"the test imports {node.name} (reads source or files)"
        if isinstance(node, ast.Constant) and isinstance(node.value, str | bytes):
            text = node.value if isinstance(node.value, str) else node.value.decode("latin-1")
            if _names_fix(text, fix_path):
                return "a string in the test names the fixed file (tests must check behaviour)"
    return ""


def resolve_js_parent_specs(code: str, test_path: str) -> str | None:
    """Rewrite `../x` import specifiers to the equivalent repo-root `./x` so
    the dd-proof allowlist (which takes only `./` paths) can vet them.
    None when one resolves outside the repository or into node_modules."""
    base = posixpath.dirname(test_path)
    bad = False

    def repl(m: re.Match[str]) -> str:
        nonlocal bad
        resolved = posixpath.normpath(posixpath.join(base, m.group(2)))
        if resolved.startswith("..") or "node_modules" in resolved.split("/"):
            bad = True
            return m.group(0)
        return f"{m.group(1)}./{resolved}{m.group(1)}"

    out = _JS_PARENT_SPEC.sub(repl, code)
    return None if bad else out


def _js_reads_source(code: str, fix_path: str) -> str:
    try:
        toks = tokenize_js(code)
    except JsVetError as exc:
        return f"the test has {exc}"
    for k, tok in enumerate(toks):
        prev = toks[k - 1] if k else None
        nxt = toks[k + 1] if k + 1 < len(toks) else None
        if tok.kind == "ident" and tok.value in JS_SOURCE_IDENTS:
            return f"the test uses {tok.value} (can turn code into text)"
        if tok.kind == "tmpl" and tok.value == "${":
            return "the test interpolates into a template string (can turn code into text)"
        if tok.kind == "punct" and tok.value in ("==", "!="):
            return f"the test uses loose {tok.value} (use === / !==)"
        if tok.kind == "punct" and tok.value in ("+", "+="):
            near = [t for t in (prev, nxt) if t is not None]
            if any(t.kind in ("str", "tmpl") for t in near):
                return "the test concatenates with a string (can turn code into text)"
        if tok.kind == "str" and _names_fix(tok.value, fix_path):
            is_spec = prev is not None and (
                prev.value in ("from", "import")
                or (prev.value == "(" and k >= 2 and toks[k - 2].value == "require")
            )
            if not is_spec:
                return "a string in the test names the fixed file (tests must check behaviour)"
    return ""


def vet_regression_test(
    code: str, *, test_path: str, fix_path: str, repo_modules: RepoIndex | frozenset[str]
) -> str:
    """'' when the regression test may count towards an auto-merge, else why not.

    repo_modules: the tree the test runs on (RepoIndex), so every imported
    repository name is resolved against its source. A bare set of module
    names has no sources: every repository import is refused (fail closed,
    ido.proof.vet.vet_python_test)."""
    language = _language(test_path)
    if language == "python":
        problem = vet_test_code(code, "python", repo_modules=repo_modules)
        return problem or _python_reads_source(code, fix_path)
    rewritten = resolve_js_parent_specs(code, test_path)
    if rewritten is None:
        return "the test imports a path outside the repository or from node_modules"
    problem = vet_test_code(rewritten, "javascript")
    return problem or _js_reads_source(code, fix_path)

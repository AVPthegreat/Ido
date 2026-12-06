"""ProofAgent: one LLM call that writes a failing test for one finding."""

from __future__ import annotations

import ast
import re
from typing import Literal

from pydantic import BaseModel, Field

from ido.llm.client import LLMClient
from ido.llm.prompts import load_prompt
from ido.llm.schema import LLMUsage
from ido.review.context import wrap_untrusted

PROMPT_NAME = "proof"
MAX_TEST_CHARS = 6000
MAX_SOURCE_CHARS = 24_000
MAX_LAYOUT_ENTRIES = 150


class ProofDraft(BaseModel):
    can_prove: bool = False
    language: Literal["python", "javascript", "typescript"] = "python"
    test_code: str = Field(default="", max_length=20_000)
    expected_exception: str = Field(default="AssertionError", max_length=80)
    explanation: str = Field(default="", max_length=2000)


class FindingBrief(BaseModel):
    key: str
    file_path: str
    line_start: int
    line_end: int
    severity: str
    category: str
    title: str
    description: str
    evidence: list[str] = Field(default_factory=list)


def _numbered(source: str, start: int, end: int) -> str:
    lines = source.splitlines()
    out = [f"{i:>5}{'>' if start <= i <= end else ' '} {ln}" for i, ln in enumerate(lines, 1)]
    text = "\n".join(out)
    if len(text) <= MAX_SOURCE_CHARS:
        return text
    # long file: keep a window around the finding
    lo = max(0, start - 150)
    hi = min(len(lines), end + 150)
    return "\n".join(out[lo:hi])[:MAX_SOURCE_CHARS]


def build_user_prompt(brief: FindingBrief, *, language: str, source: str, layout: list[str]) -> str:
    finding = (
        f"key: {brief.key}\n"
        f"file: {brief.file_path} (lines {brief.line_start}-{brief.line_end})\n"
        f"severity: {brief.severity} · category: {brief.category}\n"
        f"title: {brief.title}\n"
        f"claim: {brief.description}\n"
        "evidence:\n" + "\n".join(f"  {q}" for q in brief.evidence[:6])
    )
    shown = layout[:MAX_LAYOUT_ENTRIES]
    more = f"\n... and {len(layout) - len(shown)} more" if len(layout) > len(shown) else ""
    return "\n\n".join(
        [
            f"LANGUAGE: {language}",
            "FINDING (from Ido's reviewers):\n" + wrap_untrusted("finding", finding),
            "REPOSITORY FILES AT THE PR HEAD (paths from the root):\n"
            + wrap_untrusted("layout", "\n".join(shown) + more),
            f"SOURCE OF {brief.file_path} AT THE PR HEAD ('>' marks the reported lines):\n"
            + wrap_untrusted(brief.file_path, _numbered(source, brief.line_start, brief.line_end)),
            "Write the test now.",
        ]
    )


def write_proof(
    client: LLMClient,
    brief: FindingBrief,
    *,
    language: str,
    source: str,
    layout: list[str],
) -> tuple[ProofDraft, LLMUsage, str]:
    """Ask the model for a test. Returns (draft, usage, prompt_version)."""
    system, version = load_prompt(PROMPT_NAME)
    user = build_user_prompt(brief, language=language, source=source, layout=layout)
    draft, usage = client.structured(system=system, user=user, schema=ProofDraft, temperature=0.0)
    return draft, usage, version


def check_draft(draft: ProofDraft, language: str) -> str:
    """'' when the draft is runnable, else why it is not."""
    if not draft.can_prove:
        return "the model could not write an isolated test: " + (
            draft.explanation.strip()[:200] or "no reason given"
        )
    code = draft.test_code.strip()
    if not code:
        return "the model returned an empty test"
    if len(code) > MAX_TEST_CHARS:
        return f"the test is longer than {MAX_TEST_CHARS} characters"
    if "```" in code:
        return "the test contains a markdown fence"
    if draft.language != language:
        return f"the test is {draft.language}, the finding's file is {language}"
    if "\x00" in code:
        return "the test contains a NUL byte"
    return vet_test_code(code, language)


# --- what a proof test may not do ------------------------------------------------
#
# A proven finding's test is POSTED for maintainers to run on their own
# machines, and the model that wrote it read PR content (prompt injection).
# A test only needs to import the code under test and assert; anything that
# spawns processes, evaluates strings, touches the network, the environment
# or files outside the repository is refused before it runs. This is a
# denylist over the syntax tree (python) / the source text (js): it stops a
# careless or injected payload, it is not a sandbox (the sandbox still runs
# every test, and the comment says to review the test before running it).

_PY_BANNED_MODULES = frozenset(
    {
        "subprocess",
        "socket",
        "ssl",
        "urllib",
        "urllib3",
        "http",
        "httpx",
        "requests",
        "aiohttp",
        "ftplib",
        "smtplib",
        "telnetlib",
        "xmlrpc",
        "ctypes",
        "cffi",
        "multiprocessing",
        "pty",
        "pexpect",
        "importlib",
        "builtins",
        "runpy",
        "code",
        "codeop",
        "marshal",
        "pickle",
        "shelve",
        "webbrowser",
        "asyncio.subprocess",
        "_posixsubprocess",
        "posix",
        "nt",
        "signal",
        "resource",
        "shutil",
    }
)
_PY_BANNED_CALLS = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "globals",
        "locals",
        "vars",
        "breakpoint",
        "input",
    }
)
# attribute names refused on ANY object (so `import os as o; o.system` too)
_PY_BANNED_ATTRS = frozenset(
    {
        "system",
        "popen",
        "spawnl",
        "spawnle",
        "spawnlp",
        "spawnlpe",
        "spawnv",
        "spawnve",
        "spawnvp",
        "spawnvpe",
        "posix_spawn",
        "posix_spawnp",
        "fork",
        "forkpty",
        "kill",
        "killpg",
        "environ",
        "environb",
        "getenv",
        "getenvb",
        "putenv",
        "unsetenv",
        "chmod",
        "chown",
        "unlink",
        "rmdir",
        "removedirs",
        "rmtree",
        "symlink",
        "chdir",
        "load_module",
        "exec_module",
        "modules",  # sys.modules["subprocess"]
        "Popen",
        "check_output",
        "check_call",
        "getoutput",
        "getstatusoutput",
        "exec",
        "execl",
        "execle",
        "execlp",
        "execlpe",
        "execv",
        "execve",
        "execvp",
        "execvpe",
    }
)
_PY_OK_DUNDERS = frozenset({"__name__", "__qualname__", "__doc__", "__module__", "__init__"})
_PY_PATH_CALLS = frozenset({"open", "Path", "PurePath", "PosixPath", "fdopen", "FileIO"})


def _dotted(node: ast.expr) -> str:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        inner = _dotted(node.value)
        return f"{inner}.{node.attr}" if inner else node.attr
    return ""


def _module_banned(name: str) -> bool:
    parts = name.split(".")
    return any(".".join(parts[: i + 1]) in _PY_BANNED_MODULES for i in range(len(parts)))


def _safe_repo_path(node: ast.expr) -> bool:
    """A literal, relative path inside the repository."""
    if not (isinstance(node, ast.Constant) and isinstance(node.value, str)):
        return False
    value = node.value.replace("\\", "/")
    return bool(value) and not value.startswith(("/", "~")) and ".." not in value.split("/")


def vet_python_test(code: str) -> str:
    try:
        tree = ast.parse(code)
    except SyntaxError as exc:
        return f"the test is not valid Python: {exc.msg} (line {exc.lineno})"
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if _module_banned(alias.name):
                    return f"the test imports {alias.name}"
                if alias.name == "os" and alias.asname is not None:
                    return "the test renames the os module"
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if _module_banned(mod):
                return f"the test imports from {mod}"
            for alias in node.names:
                if (
                    alias.name in _PY_BANNED_ATTRS
                    or alias.name in _PY_BANNED_CALLS
                    or _module_banned(f"{mod}.{alias.name}" if mod else alias.name)
                ):
                    return f"the test imports {alias.name} from {mod or '.'}"
        elif isinstance(node, ast.Attribute):
            attr = node.attr
            if attr in _PY_BANNED_ATTRS:
                return f"the test uses .{attr}"
            if attr.startswith("__") and attr not in _PY_OK_DUNDERS:
                return f"the test uses .{attr}"
        elif isinstance(node, ast.Name):
            if node.id in _PY_BANNED_CALLS or node.id in ("__builtins__", "__loader__"):
                return f"the test uses {node.id}"
        elif isinstance(node, ast.Call):
            name = _dotted(node.func).rsplit(".", 1)[-1]
            if name in _PY_PATH_CALLS and (
                not node.args or not all(_safe_repo_path(a) for a in node.args[:1])
            ):
                return f"the test calls {name}() on a path that is not a relative repository path"
    return ""


_JS_BANNED = (
    (re.compile(r"\b(?:node:)?child_process\b"), "child_process"),
    (re.compile(r"\bworker_threads\b"), "worker_threads"),
    (
        re.compile(
            r"""['"](?:node:)?(?:http|https|http2|net|tls|dgram|dns|inspector|vm|cluster|repl|v8)['"]"""
        ),
        "a network / runtime module",
    ),
    (re.compile(r"\bfetch\s*\("), "fetch()"),
    (re.compile(r"\b(?:XMLHttpRequest|WebSocket|EventSource)\b"), "a network API"),
    (
        re.compile(
            r"\bprocess\s*(?:\.\s*(?:env|binding|_linkedBinding|dlopen|kill|chdir|execve|mainModule)\b|\[)"
        ),
        "process internals",
    ),
    (re.compile(r"\beval\s*\("), "eval()"),
    (re.compile(r"\b(?:new\s+)?Function\s*\("), "Function()"),
    (re.compile(r"\b(?:globalThis|global)\s*\["), "computed global access"),
    # import() / require() only with ONE plain string literal
    (
        re.compile(r"""\b(?:import|require)\s*\((?!\s*(['"])[^'"`$+]*\1\s*\))"""),
        "a computed import or require",
    ),
    (re.compile(r"\b(?:WebAssembly|Deno|Bun)\b"), "a runtime escape hatch"),
    (
        re.compile(
            r"""['"`](?:~|/(?:etc|proc|sys|dev|home|root|var|tmp|usr|run|opt|mnt|srv|bin|lib)\b)"""
        ),
        "a system path",
    ),
    (re.compile(r"""['"](?:\.\./)+[^'"]*['"]"""), "a path outside the repository"),
    (
        re.compile(
            r"\.\s*(?:rmSync|rm|unlinkSync|unlink|rmdirSync|chmodSync|chmod|chownSync|symlinkSync|writeFileSync|appendFileSync)\s*\("
        ),
        "a file-system write",
    ),
)


def vet_js_test(code: str) -> str:
    for pattern, what in _JS_BANNED:
        if pattern.search(code):
            return f"the test uses {what}"
    return ""


def vet_test_code(code: str, language: str) -> str:
    """'' when the test only does what a proof test needs, else what it may not do."""
    problem = vet_python_test(code) if language == "python" else vet_js_test(code)
    return f"refused before running: {problem}" if problem else ""

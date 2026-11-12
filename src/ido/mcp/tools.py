"""Ido's context tools: the plain-Python layer behind the MCP server.

The spec's TRD picks MCP as "a standardized way to expose GitHub/tooling
context to agents instead of writing brittle custom glue code". These five
functions ARE that context; `ido.mcp.server` publishes them as MCP tools and
`ido.mcp.client` calls them over the protocol (stdio in production, an
in-memory transport in tests and the eval harness).

  get_pr_diff          PR metadata + per-file unified patches (budgeted)
  get_file_at_ref      one file's text at a commit/branch (line-capped)
  find_related_files   import tracing from the diff (+ callers on a local repo)
  get_static_findings  deterministic static-analysis hits on the changed lines
  get_repo_learnings   the repo's remembered false positives (learnings v0)

Safety rules (every tool):
  - repository scope: a server built for one PR refuses every other repo, so
    a prompt-injected agent cannot read other repos the installation can see;
  - path/ref validation: relative paths only, no `..`, no URL metacharacters,
    refs cannot start with `-` (git argument injection);
  - bounded output: line caps and file caps on everything returned;
  - read-only: no tool writes to GitHub, git or the database.
"""

from __future__ import annotations

import re
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from ido.review.context_v1 import extract_imported_modules, module_to_paths
from ido.review.diffmodel import FileDiff, parse_files
from ido.verify.static import SIGNALS

MAX_FILE_LINES = 400
MAX_PATCH_FILES = 60
MAX_RELATED = 10
MAX_STATIC_FINDINGS = 200
MAX_LEARNINGS = 100

_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/@^~+-]{0,199}$")
_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class ToolError(ValueError):
    """A refused or failed tool call; the message is safe to show an agent."""


class ContextSource(Protocol):
    """What the tools need from a git host. GitHubClient and FakeGitHubClient
    already satisfy it; LocalGitSource adapts a local checkout."""

    def get_pull(self, repo_full_name: str, number: int) -> dict: ...

    def get_pull_files(self, repo_full_name: str, number: int) -> list[dict]: ...

    def get_file_contents(self, repo_full_name: str, path: str, ref: str = "") -> str: ...


# (files, repo_full_name, head_sha) -> [{file_path, line, rule, source, message}]
StaticProvider = Callable[[list[FileDiff], str, str], list[dict]]
# (repo_full_name, file_path | None, limit) -> [{file_path, line_bucket, fingerprint, source}]
LearningsProvider = Callable[[str, str | None, int], list[dict]]

_STATIC_PROVIDERS: list[tuple[str, StaticProvider]] = []


def register_static_provider(name: str, provider: StaticProvider) -> None:
    """Plug an extra static analyser (e.g. Semgrep) into get_static_findings.

    The built-in signal scanner always runs; registered providers add their
    own normalized hits. Idempotent per name."""
    global _STATIC_PROVIDERS
    _STATIC_PROVIDERS = [(n, p) for n, p in _STATIC_PROVIDERS if n != name]
    _STATIC_PROVIDERS.append((name, provider))


def validate_repo(repo: str) -> str:
    if not _REPO_RE.match(repo or ""):
        raise ToolError(f"invalid repository name: {repo!r} (expected owner/name)")
    return repo


def validate_path(path: str) -> str:
    """Repo-relative file path: no absolute paths, `..`, NUL, or URL syntax."""
    if not path or len(path) > 500:
        raise ToolError("path must be 1-500 characters")
    if path.startswith(("/", "-", "\\")) or "\x00" in path:
        raise ToolError(f"path must be repo-relative: {path!r}")
    if any(ch in path for ch in "?#%\\") or ":" in path:
        raise ToolError(f"path contains forbidden characters: {path!r}")
    if any(part in ("", ".", "..") for part in path.split("/")):
        raise ToolError(f"path must not contain empty, '.' or '..' segments: {path!r}")
    return path


def validate_ref(ref: str) -> str:
    if not _REF_RE.match(ref or "") or ".." in ref:
        raise ToolError(f"invalid git ref: {ref!r}")
    return ref


def static_signal_findings(files: Iterable[FileDiff]) -> list[dict]:
    """The built-in deterministic scanner over every ADDED line of the diff.

    Same regex signals G3 uses for corroboration (verify/static.py). Hits are
    tool output, so they carry rule ids and line numbers, never code text
    (keeps the block trusted when it is rendered into an agent prompt)."""
    out: list[dict] = []
    for fd in files:
        for line_no, text in fd.changed_texts:
            for name, pattern in SIGNALS:
                if pattern.search(text):
                    out.append(
                        {
                            "file_path": fd.new_path,
                            "line": line_no,
                            "rule": name,
                            "source": "ido-signals",
                        }
                    )
    return out


@dataclass
class IdoContextTools:
    source: ContextSource
    # None = unscoped (standalone use on a developer's own token); a set =
    # only these repos may be read (production: exactly the PR's repo)
    allowed_repos: set[str] | None = None
    learnings_provider: LearningsProvider | None = None
    callers_root: Path | None = None  # local checkout enables caller search
    _files_cache: dict[tuple[str, int], list[dict]] = field(default_factory=dict)

    # -- helpers -----------------------------------------------------------
    def _check_repo(self, repo: str) -> str:
        validate_repo(repo)
        if self.allowed_repos is not None and repo not in self.allowed_repos:
            raise ToolError(f"repository {repo!r} is outside this server's scope")
        return repo

    def _files(self, repo: str, pr_number: int) -> list[dict]:
        key = (repo, pr_number)
        if key not in self._files_cache:
            self._files_cache[key] = list(self.source.get_pull_files(repo, pr_number))
        return self._files_cache[key]

    # -- tools ---------------------------------------------------------------
    def get_pr_diff(self, repo: str, pr_number: int, max_files: int = MAX_PATCH_FILES) -> dict:
        self._check_repo(repo)
        max_files = max(1, min(int(max_files), MAX_PATCH_FILES))
        pull = self.source.get_pull(repo, pr_number)
        files = self._files(repo, pr_number)
        out_files = [
            {
                "path": f.get("filename", ""),
                "status": f.get("status", "modified"),
                "additions": f.get("additions"),
                "deletions": f.get("deletions"),
                "patch": f.get("patch") or "",
            }
            for f in files[:max_files]
        ]
        return {
            "repo": repo,
            "pr_number": pr_number,
            "title": pull.get("title", ""),
            "head_sha": (pull.get("head") or {}).get("sha", ""),
            "base_sha": (pull.get("base") or {}).get("sha", ""),
            "files": out_files,
            "files_total": len(files),
            "truncated": len(files) > max_files,
        }

    def get_file_at_ref(
        self, repo: str, path: str, ref: str, max_lines: int = MAX_FILE_LINES
    ) -> dict:
        self._check_repo(repo)
        validate_path(path)
        validate_ref(ref)
        max_lines = max(1, min(int(max_lines), MAX_FILE_LINES))
        try:
            text = self.source.get_file_contents(repo, path, ref=ref)
        except Exception as exc:  # noqa: BLE001 - 404s and transport errors alike
            status = getattr(exc, "status", None)
            return {"path": path, "ref": ref, "found": False, "error": f"not found ({status})"}
        lines = text.splitlines()
        return {
            "path": path,
            "ref": ref,
            "found": True,
            "total_lines": len(lines),
            "truncated": len(lines) > max_lines,
            "content": "\n".join(lines[:max_lines]),
        }

    def find_related_files(
        self, repo: str, pr_number: int, ref: str = "", max_files: int = 3
    ) -> dict:
        """Imports of the diff's added lines that exist at `ref` (default: PR head),
        plus, on a local checkout, files that import a changed module (callers)."""
        self._check_repo(repo)
        max_files = max(1, min(int(max_files), MAX_RELATED))
        if not ref:
            ref = (self.source.get_pull(repo, pr_number).get("head") or {}).get("sha", "")
        if ref:
            validate_ref(ref)
        files = parse_files(self._files(repo, pr_number))
        in_diff = {f.new_path for f in files} | {f.old_path for f in files}
        diff_text = "\n".join(f.raw for f in files)

        related: list[dict] = []
        for module in extract_imported_modules(diff_text):
            for path in module_to_paths(module):
                if len(related) >= max_files:
                    break
                if path in in_diff or any(r["path"] == path for r in related):
                    continue
                try:
                    self.source.get_file_contents(repo, path, ref=ref)
                except Exception:  # noqa: BLE001 - not in repo (stdlib / third party)
                    continue
                related.append({"path": path, "reason": f"imported by the diff ({module})"})

        if self.callers_root is not None and len(related) < max_files:
            for caller in self._local_callers(files, ref):
                if len(related) >= max_files:
                    break
                if caller["path"] in in_diff or any(r["path"] == caller["path"] for r in related):
                    continue
                related.append(caller)
        return {"repo": repo, "pr_number": pr_number, "ref": ref, "related": related}

    def _local_callers(self, files: list[FileDiff], ref: str) -> list[dict]:
        """git grep for `import mod` / `from mod import` of each changed .py module."""
        assert self.callers_root is not None
        out: list[dict] = []
        for fd in files:
            if not fd.new_path.endswith(".py"):
                continue
            module = fd.new_path[:-3].replace("/", ".")
            if module.endswith(".__init__"):
                module = module[: -len(".__init__")]
            pattern = rf"^\s*(from\s+{re.escape(module)}\s+import|import\s+{re.escape(module)}\b)"
            cmd = ["git", "-C", str(self.callers_root), "grep", "-l", "-E", pattern]
            if ref:
                cmd += [ref, "--"]
            try:
                res = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
            except (OSError, subprocess.TimeoutExpired):
                continue
            for line in res.stdout.splitlines():
                path = line.split(":", 1)[1] if ref and ":" in line else line
                if path.endswith(".py"):
                    out.append({"path": path, "reason": f"imports changed module ({module})"})
        return out

    def get_static_findings(self, repo: str, pr_number: int) -> dict:
        self._check_repo(repo)
        pull = self.source.get_pull(repo, pr_number)
        head_sha = (pull.get("head") or {}).get("sha", "")
        files = parse_files(self._files(repo, pr_number))
        findings = static_signal_findings(files)
        sources = ["ido-signals"]
        errors: list[str] = []
        for name, provider in list(_STATIC_PROVIDERS):
            try:
                findings.extend(provider(files, repo, head_sha))
                sources.append(name)
            except Exception as exc:  # noqa: BLE001 - one analyser failing must not hide the rest
                errors.append(f"{name}: {type(exc).__name__}")
        findings.sort(key=lambda f: (f["file_path"], f["line"], f["rule"]))
        return {
            "repo": repo,
            "pr_number": pr_number,
            "head_sha": head_sha,
            "sources": sources,
            "errors": errors,
            "truncated": len(findings) > MAX_STATIC_FINDINGS,
            "findings": findings[:MAX_STATIC_FINDINGS],
        }

    def get_repo_learnings(self, repo: str, file_path: str = "", limit: int = 50) -> dict[str, Any]:
        self._check_repo(repo)
        if file_path:
            validate_path(file_path)
        limit = max(1, min(int(limit), MAX_LEARNINGS))
        if self.learnings_provider is None:
            return {"repo": repo, "available": False, "learnings": []}
        items = self.learnings_provider(repo, file_path or None, limit)
        return {"repo": repo, "available": True, "learnings": items[:limit]}


def db_learnings_provider(
    session_factory: Callable[[], Any], *, close: bool = True
) -> LearningsProvider:
    """Learnings read from Ido's database (the `learnings` table).

    close=False reuses a caller-owned session (the in-process server inside a
    running pipeline) instead of opening and closing its own."""

    def provider(repo: str, file_path: str | None, limit: int) -> list[dict]:
        from sqlalchemy import select

        from ido.db.models import Learning, Repository

        session = session_factory()
        try:
            stmt = (
                select(Learning)
                .join(Repository, Repository.id == Learning.repository_id)
                .where(Repository.full_name == repo)
                .order_by(Learning.id.desc())
                .limit(limit)
            )
            if file_path:
                stmt = stmt.where(Learning.file_path == file_path)
            return [
                {
                    "file_path": row.file_path,
                    "line_bucket": row.line_bucket,
                    "approx_line": row.line_bucket * 10,
                    "fingerprint": row.fingerprint,
                    "source": row.source,
                }
                for row in session.scalars(stmt)
            ]
        finally:
            if close:
                session.close()

    return provider


class LocalGitSource:
    """ContextSource over a local checkout: the 'PR' is base...head.

    Used by the standalone server (`ido mcp serve --local-repo .`) so Claude
    Code / Claude Desktop can review a branch with no GitHub token at all.
    Any repo name and PR number map to this one comparison."""

    def __init__(self, repo_path: str | Path, base: str = "main", head: str = "HEAD") -> None:
        self.root = Path(repo_path).resolve()
        self.base = validate_ref(base)
        self.head = validate_ref(head)

    def _git(self, *args: str) -> str:
        res = subprocess.run(
            ["git", "-C", str(self.root), *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        if res.returncode != 0:
            from ido.github.client import GitHubError

            raise GitHubError(404, res.stderr.strip()[:200] or "git error")
        return res.stdout

    def get_pull(self, repo_full_name: str, number: int) -> dict:
        head_sha = self._git("rev-parse", self.head).strip()
        base_sha = self._git("rev-parse", self.base).strip()
        title = self._git("log", "-1", "--format=%s", self.head).strip()
        return {
            "number": number,
            "title": title,
            "body": "",
            "head": {"sha": head_sha, "ref": self.head},
            "base": {"sha": base_sha, "ref": self.base},
        }

    def get_pull_files(self, repo_full_name: str, number: int) -> list[dict]:
        from ido.review.local import split_diff

        return split_diff(self._git("diff", "--no-color", f"{self.base}...{self.head}"))

    def get_file_contents(self, repo_full_name: str, path: str, ref: str = "") -> str:
        validate_path(path)
        return self._git("show", f"{validate_ref(ref or self.head)}:{path}")

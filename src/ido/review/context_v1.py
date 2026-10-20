"""Context builder v1: full changed files + cheap related-file tracing.

v0 reviewed the diff alone. v1 adds grep-level context (plan Phase 6 —
still no tree-sitter):

  1. extract imports from the diff's ADDED lines (python-shaped today)
  2. map module names to candidate repo paths (pkg/mod.py, pkg/mod/__init__.py)
  3. fetch candidates that exist at the PR head, skipping files already in
     the diff, bounded by related_files_max and a per-file line cap
  4. attach as extra <untrusted_source name="related_file" path=...> blocks

Cost control is the design center: bounded candidate count, bounded size,
404s are free (file doesn't exist), and any fetch error degrades to v0 —
context enrichment must never fail a review.
"""

from __future__ import annotations

import logging
import re

from ido.github.client import GitHubClient, GitHubError
from ido.github.fake import FakeGitHubClient
from ido.review.context import ReviewContext

logger = logging.getLogger("ido.context_v1")

_IMPORT_RE = re.compile(
    r"^\+\s*(?:from\s+([\w.]+)\s+import|import\s+([\w.]+(?:\s*,\s*[\w.]+)*))",
    re.MULTILINE,
)
RELATED_LINE_CAP = 120


def extract_imported_modules(diff_text: str) -> list[str]:
    """Top-level module paths imported by the diff's added lines."""
    modules: list[str] = []
    for m in _IMPORT_RE.finditer(diff_text):
        for group in m.groups():
            if not group:
                continue
            for name in group.split(","):
                name = name.strip().split(" as ")[0].strip()
                if name and name not in modules:
                    modules.append(name)
    return modules


def module_to_paths(module: str) -> list[str]:
    """`a.b` -> a/b.py, a/b/__init__.py (relative; repo root = cwd assumption)."""
    base = module.replace(".", "/")
    return [f"{base}.py", f"{base}/__init__.py"]


def build_related_context(
    github: GitHubClient | FakeGitHubClient,
    repo_full_name: str,
    ref: str,
    ctx: ReviewContext,
    *,
    max_files: int,
) -> list[tuple[str, str]]:
    """Fetch related files at ref. Returns [(path, content)] (truncated)."""
    diff_paths = {f.new_path for f in ctx.included} | {f.old_path for f in ctx.included}
    diff_text = ctx.render_diff()
    candidates: list[str] = []
    for module in extract_imported_modules(diff_text):
        for path in module_to_paths(module):
            if path not in candidates and path not in diff_paths:
                candidates.append(path)

    related: list[tuple[str, str]] = []
    for path in candidates:
        if len(related) >= max_files:
            break
        try:
            content = github.get_file_contents(repo_full_name, path, ref=ref)
        except GitHubError:
            continue  # not in this repo (or stdlib) — free
        except Exception:  # noqa: BLE001 - transient error: degrade to v0
            logger.warning("related-file fetch failed for %s, skipping", path)
            continue
        lines = content.splitlines()
        if len(lines) > RELATED_LINE_CAP:
            lines = lines[:RELATED_LINE_CAP] + ["... (truncated)"]
        related.append((path, "\n".join(lines)))
    return related

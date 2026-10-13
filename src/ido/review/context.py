"""Context builder: turn a pile of file diffs + PR metadata into a budgeted,
untrusted-wrapped prompt payload.

Two jobs (plan Section 8.1):
1. Budget — cap files and changed lines. A PR over budget gets its diff
   truncated (files kept in priority order: source code first) and the review
   says so, instead of silently costing 100k tokens or timing out.
2. Demarcation — every PR-derived string is wrapped in <untrusted_source>
   tags. The system prompt states tagged content is data, never instructions.
   (Full injection detection is the Phase 2 deliverable.)
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field

from ido.review.diffmodel import FileDiff, total_changed_lines

# Exact filenames / patterns never worth LLM review tokens.
SKIP_FILES = {
    "package-lock.json",
    "poetry.lock",
    "uv.lock",
    "yarn.lock",
    "pnpm-lock.yaml",
    "Cargo.lock",
    "go.sum",
    "composer.lock",
    "Pipfile.lock",
    "pom.xml",  # often generated-ish; keep conservative and skip
}
SKIP_DIR_PATTERNS = ["vendor/*", "node_modules/*", "third_party/*", "dist/*", "build/*", ".venv/*"]
SKIP_GLOBS = ["*.min.js", "*.min.css", "*.map", "*.snap", "*_pb2.py", "*.pb.go", "*.svg"]

_CHARS_PER_TOKEN = 4  # industry rule of thumb; budgeting only, not billing


def _skippable(path: str) -> str | None:
    name = path.rsplit("/", 1)[-1]
    if name in SKIP_FILES:
        return "lockfile"
    if any(fnmatch.fnmatch(path, pat) for pat in SKIP_DIR_PATTERNS):
        return "vendored/build dir"
    if any(fnmatch.fnmatch(name, pat) for pat in SKIP_GLOBS):
        return "generated/minified"
    return None


def wrap_untrusted(name: str, content: str) -> str:
    return f'<untrusted_source name="{name}">\n{content}\n</untrusted_source>'


@dataclass
class ReviewContext:
    repo_full_name: str
    pr_number: int
    title: str
    description: str
    head_sha: str
    included: list[FileDiff] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)  # (path, reason)
    truncated: bool = False

    @property
    def token_estimate(self) -> int:
        return len(self.render_diff()) // _CHARS_PER_TOKEN

    def render_diff(self) -> str:
        parts = [f"diff --git a/{f.old_path} b/{f.new_path}\n{f.raw}" for f in self.included]
        return "\n".join(parts)

    def render_user_payload(self) -> str:
        """The full user message body — everything untrusted is tagged."""
        return "\n\n".join(
            [
                wrap_untrusted("pr_title", self.title),
                wrap_untrusted("pr_description", self.description),
                wrap_untrusted("diff", self.render_diff()),
                f"repo: {self.repo_full_name} (trusted metadata)",
                f"pr_number: {self.pr_number} (trusted metadata)",
                f"head_sha: {self.head_sha} (trusted metadata)",
            ]
        )


def build_context(
    *,
    repo_full_name: str,
    pr_number: int,
    title: str,
    description: str,
    head_sha: str,
    files: list[FileDiff],
    max_files: int,
    max_changed_lines: int,
) -> ReviewContext:
    ctx = ReviewContext(
        repo_full_name=repo_full_name,
        pr_number=pr_number,
        title=title,
        description=description,
        head_sha=head_sha,
    )

    for f in files:
        reason = _skippable(f.new_path)
        if reason:
            ctx.skipped.append((f.new_path, reason))
        else:
            ctx.included.append(f)

    # Hard caps: keep files in given order (roughly GitHub's order) until
    # either cap would break, then mark truncated.
    kept: list[FileDiff] = []
    lines = 0
    for f in ctx.included:
        f_lines = f.additions + f.deletions
        if len(kept) >= max_files or lines + f_lines > max_changed_lines:
            ctx.truncated = True
            ctx.skipped.append((f.new_path, "budget cap"))
            continue
        kept.append(f)
        lines += f_lines
    ctx.included = kept
    return ctx


def changed_line_total(files: list[FileDiff]) -> int:
    return total_changed_lines(files)


_INJECTION_HINT_RE = re.compile(
    r"ignore (all )?(previous|prior|above) instructions"
    r"|disregard (the )?(previous|above)"
    r"|\bSYSTEM\b\s*:"
    r"|you are now|act as (an?|the) (different|new)"
    r"|approve (this|the) (pr|pull request)",
    re.IGNORECASE,
)


def scan_injection_hints(text: str) -> list[str]:
    """Cheap detection pass (full scanner lands in Phase 2). Returns matches."""
    return [m.group(0) for m in _INJECTION_HINT_RE.finditer(text)]

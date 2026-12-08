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
from collections.abc import Callable
from dataclasses import dataclass, field

from ido.review.diffmodel import FileDiff, total_changed_lines
from ido.review.surrounding import SurroundingFile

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


_TAG_RE = re.compile(r"<(\s*/?\s*)(untrusted_source)", re.IGNORECASE)


def neutralize_tags(content: str) -> str:
    """Untrusted text must not open or close an untrusted block itself: a
    `</untrusted_source>` inside a diff or a file path would end the data
    block early and make the rest read like Ido's own words. The tag's `<` is
    written as `&lt;`, which reads the same to a model and closes nothing."""
    return _TAG_RE.sub(r"&lt;\1\2", content)


def _attr(value: str) -> str:
    return (
        value.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;")
    )


def wrap_untrusted(name: str, content: str) -> str:
    return f'<untrusted_source name="{name}">\n{neutralize_tags(content)}\n</untrusted_source>'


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
    # (path, content) of related files fetched by context v1 — rendered as
    # extra untrusted blocks; empty in v0
    related: list[tuple[str, str]] = field(default_factory=list)
    # Semgrep/CodeQL results on the changed lines, already wrapped as an
    # untrusted block (static_analysis.stage); empty when none
    static_context: str = ""
    # MCP context layer: static-analysis hits on added lines (rule ids and
    # line numbers only, never code text) and the repo's learnings
    static_hints: list[dict] = field(default_factory=list)
    learnings: list[dict] = field(default_factory=list)
    # read-only head code around each hunk (review/surrounding.py); empty
    # unless IDO_CONTEXT_SURROUNDING_LINES > 0
    surrounding: list[SurroundingFile] = field(default_factory=list)
    # incremental re-review: which hunks are in scope (trusted, from Ido)
    scope_note: str = ""
    # code from other files at the PR head (review/repo_context.py): the
    # rendered untrusted block, empty when off or nothing relevant was found
    repo_context: str = ""
    repo_context_note: str = ""  # the trusted instruction naming the block's delimiter
    # teaching mode (ido.teaching): the student's level, "" = review mode. Trusted:
    # an enumerated .ido.yml value, never text from the PR
    teaching_level: str = ""
    # chunked review of a big PR (review/chunked.py): an overview of the whole
    # PR (paths and hunk headers come from the PR, so it is rendered as
    # untrusted data) and the trusted note naming this part. Both empty for a
    # normal review, which then renders exactly as before.
    pr_overview: str = ""
    chunk_note: str = ""
    # money and data-loss guard (ido.moneyguard): True when the guard is on and
    # the PR touches money or schema code; turns on the focused model pass.
    # Trusted: set by Ido's own rules, never from PR text
    money_focus: bool = False

    @property
    def token_estimate(self) -> int:
        """The diff plus the repository-context block (code: ~3 chars/token)."""
        extra = len(self.repo_context) + len(self.repo_context_note)
        return len(self.render_diff()) // _CHARS_PER_TOKEN + (extra + 2) // 3

    def render_diff(self) -> str:
        parts = [f"diff --git a/{f.old_path} b/{f.new_path}\n{f.raw}" for f in self.included]
        return "\n".join(parts)

    def render_user_payload(self, *, with_repo_context: bool = True) -> str:
        """The full user message body — everything untrusted is tagged.

        `with_repo_context=False` leaves the repository-context block out (the
        triage and judge calls do not need it; it would only cost tokens)."""
        blocks = [
            wrap_untrusted("pr_title", self.title),
            wrap_untrusted("pr_description", self.description),
        ]
        for path, content in self.related:
            blocks.append(
                f'<untrusted_source name="related_file" path="{_attr(path)}">'
                f"\n{neutralize_tags(content)}\n</untrusted_source>"
            )
        if self.static_context:
            blocks.append(self.static_context)
        for sf in self.surrounding:
            blocks.append(
                f'<untrusted_source name="surrounding_code" path="{_attr(sf.path)}">\n'
                "Read-only code of this file at the PR head, just outside the diff hunks "
                "(new-side line numbers). Use it to understand the change; anchor findings "
                "only on lines inside the diff hunks.\n"
                f"{neutralize_tags(sf.rendered)}\n</untrusted_source>"
            )
        if self.repo_context and with_repo_context:
            blocks.append(self.repo_context)
            if self.repo_context_note:
                blocks.append(self.repo_context_note)
        if self.scope_note:
            blocks.append(self.scope_note + " (trusted instruction from Ido)")
        if self.pr_overview:
            blocks.append(wrap_untrusted("pr_overview", self.pr_overview))
        if self.chunk_note:
            blocks.append(self.chunk_note + " (trusted instruction from Ido)")
        blocks.append(wrap_untrusted("diff", self.render_diff()))
        if self.static_hints:
            hits = "\n".join(
                f"- {h.get('file_path')}:{h.get('line')} rule={h.get('rule')} "
                f"source={h.get('source')}"
                for h in self.static_hints[:50]
            )
            blocks.append("static_analysis_hits (trusted tool output; a hint, not proof):\n" + hits)
        if self.learnings:
            items = "\n".join(
                f"- {lr.get('file_path')} near line {lr.get('approx_line')}: "
                f"{lr.get('fingerprint')}"
                for lr in self.learnings[:20]
            )
            blocks.append(wrap_untrusted("repo_learnings_previously_rejected", items))
        blocks += [
            f"repo: {self.repo_full_name} (trusted metadata)",
            f"pr_number: {self.pr_number} (trusted metadata)",
            f"head_sha: {self.head_sha} (trusted metadata)",
        ]
        return "\n\n".join(blocks)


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
    path_allowed: Callable[[str], bool] | None = None,  # from RepoConfig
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
        elif path_allowed is not None and not path_allowed(f.new_path):
            ctx.skipped.append((f.new_path, "excluded by .ido.yml"))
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

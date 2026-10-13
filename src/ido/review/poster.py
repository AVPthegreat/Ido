"""Poster: publishes one summary + budgeted inline comments, all sanitized.

Pure code, no LLM (plan 8.3). Idempotency: the caller checks the partial
unique index (one posted review per PR+commit) before calling; inline
comments are built only from gate-passed findings within the budget.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from ido.github.client import GitHubClient
from ido.github.fake import FakeGitHubClient
from ido.github.sanitize import MAX_COMMENT_CHARS, sanitize_comment
from ido.verify.gate import GatedFinding

_SEVERITY_ICON = {"critical": "🚨", "high": "⚠️", "medium": "◈", "low": "•"}


def format_inline_comment(g: GatedFinding) -> str:
    d = g.draft
    icon = _SEVERITY_ICON.get(d.severity.value if hasattr(d.severity, "value") else d.severity, "•")
    sev = d.severity.value if hasattr(d.severity, "value") else str(d.severity)
    cat = d.category.value if hasattr(d.category, "value") else str(d.category)
    lines = [
        f"**{icon} {sev.upper()} · {cat}** — {d.title}",
        "",
        sanitize_comment(d.description, max_chars=1500),
    ]
    if d.evidence:
        quoted = "\n".join(f"> {e}" for e in d.evidence[:4])
        lines += ["", f"> **Evidence**\n{quoted}"]
    if d.suggested_fix:
        lines += ["", f"**Suggested fix**: {sanitize_comment(d.suggested_fix, max_chars=800)}"]
    lines += ["", f"*{g.external_key} · confidence {d.confidence:.2f} · verified by G0*"]
    return "\n".join(lines)[:MAX_COMMENT_CHARS]


def format_summary(
    *,
    postable: list[GatedFinding],
    rejected_count: int,
    truncated: bool,
    skipped: list[tuple[str, str]],
    injection_flag: bool,
    model_summary: str,
    prompt_version: str,
    model_id: str,
) -> str:
    counts: dict[str, int] = {}
    for g in postable:
        sev = (
            g.draft.severity.value if hasattr(g.draft.severity, "value") else str(g.draft.severity)
        )
        counts[sev] = counts.get(sev, 0) + 1

    lines = ["## Ido review", ""]
    if model_summary:
        lines += [sanitize_comment(model_summary, max_chars=1000), ""]
    if postable:
        lines.append(
            "**"
            + ", ".join(f"{n} {sev}" for sev, n in sorted(counts.items()))
            + f"** — {len(postable)} verified finding(s) below."
        )
    else:
        lines.append("No verified findings. 🎉")
    if rejected_count:
        lines.append(
            f"\n*{rejected_count} candidate finding(s) were produced but rejected or "
            "uncertain — not posted, stored for eval.*"
        )
    if truncated:
        lines.append("\n*⚠️ Diff exceeded the review budget and was truncated.*")
    if skipped:
        shown = ", ".join(path for path, _ in skipped[:8])
        lines.append(f"\n*Skipped (lockfiles/vendored/budget): {shown}*")
    if injection_flag:
        lines.append(
            "\n*🛡️ Instruction-like content was detected in PR text and ignored "
            "(untrusted-content policy).*"
        )
    lines.append(f"\n*reviewer prompt {prompt_version} · {model_id}*")
    return sanitize_comment("\n".join(lines))


@dataclass
class PostOutcome:
    posted: bool
    review_id: int | None = None
    inline_posted: list[str] = field(default_factory=list)  # external_keys


def post_review(
    client: GitHubClient | FakeGitHubClient,
    *,
    repo_full_name: str,
    pr_number: int,
    summary: str,
    inline: list[tuple[str, int, str]],  # (path, line, body) already budgeted
) -> PostOutcome:
    resp = client.post_review(
        repo_full_name,
        pr_number,
        body=summary,
        comments=[{"path": path, "line": line, "body": body} for path, line, body in inline],
    )
    return PostOutcome(posted=True, review_id=int(resp.get("id", 0)))

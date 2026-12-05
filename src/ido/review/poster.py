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
from ido.static_analysis.fusion import provenance_label
from ido.teaching.config import TeachingConfig
from ido.verify.gate import GatedFinding

_SEVERITY_ICON = {"critical": "🚨", "high": "⚠️", "medium": "◈", "low": "•"}


def _verdict_label(g: GatedFinding) -> str:
    if g.provenance.get("authoritative"):
        return "static analysis (deterministic) + G0"
    verdict = g.verifier.get("verdict")
    if verdict == "CONFIRMED":
        return "verified: G0 + G2 CONFIRMED"
    if verdict == "PLAUSIBLE":
        return "verified: G0 + G2 PLAUSIBLE (possible issue)"
    return "verified by G0"


def format_inline_comment(g: GatedFinding, teaching: TeachingConfig | None = None) -> str:
    if teaching is not None:
        from ido.teaching.comments import format_teaching_comment

        return format_teaching_comment(g, teaching)
    d = g.draft
    icon = _SEVERITY_ICON.get(d.severity.value if hasattr(d.severity, "value") else d.severity, "•")
    sev = d.severity.value if hasattr(d.severity, "value") else str(d.severity)
    cat = d.category.value if hasattr(d.category, "value") else str(d.category)
    title_prefix = "Possible issue — " if g.soften else ""
    lines = [
        f"**{icon} {sev.upper()} · {cat}** — {title_prefix}{d.title}",
        "",
        sanitize_comment(d.description, max_chars=1500),
    ]
    if d.evidence:
        # evidence quotes PR code (and static-tool dataflow text): sanitize too
        quoted = "\n".join(f"> {sanitize_comment(e, max_chars=300)}" for e in d.evidence[:4])
        lines += ["", f"> **Evidence**\n{quoted}"]
    if g.verifier.get("justification"):
        lines += [
            "",
            f"**Verifier**: {sanitize_comment(str(g.verifier['justification']), max_chars=400)}",
        ]
    if g.verifier.get("corroboration"):
        signals = ", ".join(g.verifier["corroboration"])
        lines += ["", f"*Corroborated by static scan: {sanitize_comment(signals, max_chars=100)}*"]
    if g.provenance.get("static"):
        found_by = sanitize_comment(provenance_label(g.provenance), max_chars=300)
        lines += ["", f"*Found by {found_by}*"]
    if d.suggested_fix:
        lines += ["", f"**Suggested fix**: {sanitize_comment(d.suggested_fix, max_chars=800)}"]
    lines += ["", f"*{g.external_key} · confidence {d.confidence:.2f} · {_verdict_label(g)}*"]
    return "\n".join(lines)[:MAX_COMMENT_CHARS]


def format_summary(
    *,
    categories_off_note: str = "",
    postable: list[GatedFinding],
    rejected_count: int,
    truncated: bool,
    skipped: list[tuple[str, str]],
    injection_flag: bool,
    model_summary: str,
    prompt_version: str,
    model_id: str,
    degraded_note: str = "",
    static_line: str = "",
    still_open: list[tuple[str, str, int, str]] | None = None,
    scope_note: str = "",
    coverage_note: str = "",
    money_line: str = "",
) -> str:
    counts: dict[str, int] = {}
    for g in postable:
        sev = (
            g.draft.severity.value if hasattr(g.draft.severity, "value") else str(g.draft.severity)
        )
        counts[sev] = counts.get(sev, 0) + 1

    lines = ["## Ido review", ""]
    if degraded_note:
        lines += [f"> ⚠️ {degraded_note}", ""]
    if scope_note:
        lines += [f"*{scope_note}*", ""]
    if coverage_note:
        lines += [coverage_note, ""]
    if model_summary:
        lines += [sanitize_comment(model_summary, max_chars=1000), ""]
    if postable:
        lines.append(
            "**"
            + ", ".join(f"{n} {sev}" for sev, n in sorted(counts.items()))
            + f"** — {len(postable)} verified finding(s) below."
        )
    elif still_open:
        lines.append("No new findings on this commit.")
    else:
        lines.append("No verified findings. 🎉")
    if money_line:
        # trusted text from ido.moneyguard (rule titles, PR paths in backticks)
        lines += ["", money_line]
    if still_open:
        lines.append(
            f"\n**Still open from earlier commits ({len(still_open)})**, not repeated here; "
            "resolve or dismiss them on their original comments:"
        )
        for key, path, line, title in still_open[:10]:
            lines.append(
                f"- `{sanitize_comment(key, max_chars=40)}` "
                f"`{sanitize_comment(path, max_chars=120)}:{line}`: "
                f"{sanitize_comment(title, max_chars=140)}"
            )
        if len(still_open) > 10:
            lines.append(f"- and {len(still_open) - 10} more (see the dashboard)")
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
    if static_line:
        lines.append(f"\n*{static_line}*")
    if categories_off_note:
        lines.append(f"\n*{categories_off_note}*")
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

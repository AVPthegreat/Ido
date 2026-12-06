"""Poster: publishes one summary + budgeted inline comments, all sanitized.

Pure code, no LLM (plan 8.3). Idempotency: the caller checks the partial
unique index (one posted review per PR+commit) before calling; inline
comments are built only from gate-passed findings within the budget.

Rendering (docs/comments.md): GitHub strips custom colour, so colour comes
from emoji severity badges and code/suggestion blocks only. The layout is
built from trusted pieces (headings, tables, ``<details>``) and every piece
of untrusted text (model output, PR paths, quoted code) is sanitized on its
own before it is placed in that layout. The whole body is NOT run through
``sanitize_comment`` again: that would flatten our own tables and strip the
``<details>`` blocks.

Every body leaves through ``render_guard.guard`` (PR #43): if the final
markdown would render anything live outside code that the layout did not put
there (its ``<details>`` tags and its own blob links), the same comment is
rebuilt with every untrusted field in a code block (``_safe_inline``,
``_safe_summary``). The GitHub clients run the guard again before sending.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from urllib.parse import quote

from ido.github.client import GitHubClient
from ido.github.fake import FakeGitHubClient
from ido.github.render_guard import fence_untrusted, guard
from ido.github.sanitize import (
    MAX_COMMENT_CHARS,
    code_span,
    escape_table_pipes,
    fence,
    first_code_block,
    labelled,
    layout_details_open,
    longest_backtick_run,
    one_line,
    open_fence,
    sanitize_comment,
    shorten_backtick_runs,
)
from ido.static_analysis.fusion import provenance_label
from ido.teaching.config import TeachingConfig
from ido.verify.gate import GatedFinding

SEVERITY_ORDER = ("critical", "high", "medium", "low")
SEVERITY_BADGE = {
    "critical": "🔴 **Critical**",
    "high": "🟠 **High**",
    "medium": "🟡 **Medium**",
    "low": "🔵 **Low**",
}
SEVERITY_DOT = {"critical": "🔴", "high": "🟠", "medium": "🟡", "low": "🔵"}
_VERDICT = {
    "critical": "🔴 Fix before merge",
    "high": "🟠 Fix before merge",
    "medium": "🟡 Worth a look",
    "low": "🔵 Minor notes",
}
CLEAN_LINE = "✅ Ido found nothing worth your time in this PR."
MAX_SUMMARY_CHARS = 12000  # GitHub allows 65536; this keeps a summary phone-sized
MAX_SUMMARY_ROWS = 10
_WHY_CHARS = 600
_FIX_CHARS = 800
MAX_EVIDENCE_QUOTES = 4
MAX_EVIDENCE_CHARS = 300  # per quote

_LANG_BY_EXT = {
    "py": "python",
    "js": "javascript",
    "jsx": "jsx",
    "ts": "typescript",
    "tsx": "tsx",
    "go": "go",
    "rb": "ruby",
    "java": "java",
    "kt": "kotlin",
    "rs": "rust",
    "php": "php",
    "cs": "csharp",
    "c": "c",
    "h": "c",
    "cpp": "cpp",
    "sql": "sql",
    "sh": "bash",
    "yml": "yaml",
    "yaml": "yaml",
}
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


# --- small helpers -------------------------------------------------------------


def severity_of(g: GatedFinding) -> str:
    s = g.draft.severity
    return s.value if hasattr(s, "value") else str(s)


def _cat(g: GatedFinding) -> str:
    c = g.draft.category
    return c.value if hasattr(c, "value") else str(c)


def confidence_percent(confidence: float) -> int:
    """Confidence as a whole percent, rounded DOWN and capped at 99.

    Floor, never round: 0.999 is 99%, not 100%. No finding is ever shown as
    100% certain (a model's 1.0 included). ``Decimal(repr(x))`` avoids float
    noise: ``0.29 * 100`` is ``28.999...`` in binary floating point.
    """
    try:
        pct = int(
            (Decimal(repr(float(confidence))) * 100).to_integral_value(rounding="ROUND_FLOOR")
        )
    except (InvalidOperation, ValueError, TypeError, OverflowError):
        return 0
    return max(0, min(99, pct))


def confidence_label(confidence: float) -> str:
    """``95% confident`` (see ``confidence_percent``)."""
    return f"{confidence_percent(confidence)}% confident"


def _verdict_label(g: GatedFinding) -> str:
    if g.provenance.get("authoritative"):
        return "static analysis (deterministic) + G0"
    verdict = g.verifier.get("verdict")
    if verdict == "CONFIRMED":
        return "verified: G0 + G2 CONFIRMED"
    if verdict == "PLAUSIBLE":
        return "verified: G0 + G2 PLAUSIBLE (possible issue)"
    return "verified by G0"


def _sanitized_block(text: str, max_chars: int) -> str:
    """Model prose for its own paragraph. ``sanitize_comment`` re-fences every
    code block and closes what it truncates, so nothing is left open. Runs of
    more than 16 backticks are shortened first (shorten_backtick_runs), so a
    re-fenced block, and the layout fences that must be longer, stay short."""
    return sanitize_comment(shorten_backtick_runs(text), max_chars=max_chars)


def _balanced(text: str) -> str:
    """Close a fence left open (only our own layout can leave one: see ``_cap``)."""
    marker = open_fence(text)
    return text if marker is None else f"{text}\n{marker}"


TRUNCATED_NOTE = "*(truncated)*"


def _closing(head: str) -> str:
    """What to append to a cut ``head``: close its open fence, say it was
    truncated, close the ``<details>`` blocks the layout opened."""
    marker = open_fence(head)
    tail = f"\n{marker}" if marker is not None else ""
    tail += f"\n\n{TRUNCATED_NOTE}"
    return tail + "\n\n</details>" * layout_details_open(head)


def _cap(text: str, limit: int) -> str:
    """At most ``limit`` characters, cut at a line boundary: the partial line is
    dropped, then whatever the cut went through (a fence, ``<details>``) is
    closed. Never a hard slice: a slice can leave a code span or fence open,
    and the quoted text after it would render as live markdown."""
    if len(text) <= limit:
        return text
    lines = text[: limit + 1].split("\n")[:-1]  # the last piece is partial (or empty)
    while lines:
        head = "\n".join(lines).rstrip()
        tail = _closing(head)
        if len(head) + len(tail) <= limit:
            return head + tail
        lines.pop()
    return TRUNCATED_NOTE


def _layout_fence(body: str, info: str, ticks: int) -> list[str]:
    """A fence of the layout, at least ``ticks`` backticks long. ``ticks=0`` is
    the measuring pass of ``format_inline_comment``: a placeholder fence with
    no backticks, so only the backtick runs of the content are measured."""
    if ticks <= 0:
        return ["~~~", body, "~~~"]
    return fence(body, info, min_ticks=ticks)


def _lang(path: str) -> str:
    return _LANG_BY_EXT.get(path.rsplit(".", 1)[-1].lower(), "") if "." in path else ""


MAX_PATH_CHARS = 160


def short_path(path: str, max_chars: int = MAX_PATH_CHARS) -> str:
    """A path for a label: long backtick runs shortened (shorten_backtick_runs),
    then, if still too long, its start replaced by "…" (the file name is the
    useful end)."""
    path = shorten_backtick_runs(_CONTROL_RE.sub("", path))
    if len(path) <= max_chars:
        return path
    return "…" + path[-max(1, max_chars - 1) :]


def _location(g: GatedFinding, max_path: int = MAX_PATH_CHARS) -> str:
    d = g.draft
    lines = f"{d.line_start}" if d.line_end == d.line_start else f"{d.line_start}-{d.line_end}"
    return f"{short_path(d.file_path, max_path)}:{lines}"


def evidence_quotes(evidence: list[str]) -> list[str]:
    """The quoted diff lines shown on a finding: at most MAX_EVIDENCE_QUOTES
    quotes, each cut to MAX_EVIDENCE_CHARS, control characters removed, runs
    of more than 16 backticks shortened (shorten_backtick_runs)."""
    return [
        shorten_backtick_runs(_CONTROL_RE.sub("", e)[:MAX_EVIDENCE_CHARS])
        for e in evidence[:MAX_EVIDENCE_QUOTES]
    ]


def _evidence_lines(g: GatedFinding, ticks: int) -> list[str]:
    """The proof of the finding, shown OPEN under the title: the file path and
    line (or range), then the exact lines quoted from the diff."""
    d = g.draft
    where = code_span(_location(g))
    quotes = evidence_quotes(d.evidence)
    if not quotes:
        return ["", f"**Where:** {where}"]
    return [
        "",
        f"**Evidence** · {where}",
        "",
        *_layout_fence("\n".join(quotes), _lang(d.file_path), ticks),
    ]


def blob_url(repo_full_name: str, head_sha: str, path: str, start: int, end: int) -> str:
    """The github.com URL of file:line(s) at the reviewed commit ("" when no repo/sha).

    Every part is percent-encoded, so the URL has no space, parenthesis or
    newline: it can only be the target of the link the layout builds. The
    render guard trusts exactly these URLs (``summary_links``).
    """
    if not repo_full_name or not head_sha:
        return ""
    anchor = f"#L{start}" if end == start else f"#L{start}-L{end}"
    return (
        f"https://github.com/{quote(repo_full_name, safe='/')}/blob/"
        f"{quote(head_sha, safe='')}/{quote(path, safe='/')}{anchor}"
    )


def blob_link(repo_full_name: str, head_sha: str, path: str, start: int, end: int) -> str:
    """Markdown link to file:line(s) at the reviewed commit; plain code when no repo/sha."""
    shown = short_path(path)
    label = f"{shown}:{start}" if end == start else f"{shown}:{start}-{end}"
    span = code_span(label)
    url = blob_url(repo_full_name, head_sha, path, start, end)
    return f"[{span}]({url})" if url else span


# --- proof hook (P0-1, filled by the proof-carrying-findings work) ---------------


@dataclass(frozen=True)
class Proof:
    """A test Ido ran against the PR head. ``failed=True`` means the bug is proven."""

    failed: bool
    test_code: str
    command: str = ""
    language: str = ""
    output: str = ""


def _proof_lines(proof: Proof, path: str, ticks: int) -> tuple[list[str], list[str]]:
    """(visible lines, lines for inside the details block)."""
    test_code, command, output = (
        shorten_backtick_runs(x) for x in (proof.test_code, proof.command, proof.output[-1500:])
    )
    if proof.failed:
        visible = ["", "✅ **Proven:** test fails on this PR"]
    else:
        visible = ["", "🧪 *Ido wrote a test for this; it passes, so this is not proven.*"]
    lang = proof.language or _lang(path)
    inner = ["", "**Test**", "", *_layout_fence(test_code, lang, ticks)]
    if command:
        inner += ["", "**Run it**", "", *_layout_fence(command, "bash", ticks)]
    if output:
        inner += ["", "**Output**", "", *_layout_fence(output, "", ticks)]
    return visible, inner


# --- suggested fix -------------------------------------------------------------


def _anchor_clamped(g: GatedFinding) -> bool:
    return any(c.check_name == "anchor_clamped" for c in g.checks)


def _fix_lines(g: GatedFinding, ticks: int) -> list[str]:
    """The suggested fix: prose, then the first code block of the fix.

    A ```suggestion block (one click "Commit suggestion" on GitHub) replaces
    exactly the commented lines. Every inline comment is anchored on one line
    (``post_review`` sends ``line`` only), so a suggestion is kept only when
    the fix is written as one, the finding claims exactly that one line, the
    gate did not move the anchor (``anchor_clamped``: the model meant other
    lines) and the fix is exactly one line long. Any other code stays a plain
    code block, so a click never replaces the wrong lines.
    """
    d = g.draft
    if not d.suggested_fix.strip():
        return []
    prose, code, info = first_code_block(shorten_backtick_runs(d.suggested_fix))
    out = ["", "**💡 Suggested fix**"]
    if prose:
        out += ["", _sanitized_block(prose, _FIX_CHARS)]
    if code is not None:
        commented_lines = 1  # see post_review: one anchor line per comment
        can_suggest = (
            info == "suggestion"
            and d.line_start == d.line_end
            and not _anchor_clamped(g)
            and len(code.splitlines()) == commented_lines
        )
        label = "suggestion" if can_suggest else (info if info != "suggestion" else "")
        out += ["", *_layout_fence(code, label or _lang(d.file_path), ticks)]
    return out


# --- inline comment ------------------------------------------------------------


def format_inline_comment(
    g: GatedFinding,
    teaching: TeachingConfig | None = None,
    *,
    proof: Proof | None = None,
) -> str:
    """One finding as a GitHub inline comment (layout in docs/comments.md).

    Every fence of the layout (evidence, fix code, proof test, command and
    output) is longer than any backtick run anywhere else in the comment, so
    no fence in model text can close one of them or be closed by one: the
    comment is laid out once with placeholder fences to measure the longest
    backtick run, then with layout fences one tick longer (three at least)."""
    if teaching is not None:
        from ido.teaching.comments import format_teaching_comment

        return format_teaching_comment(g, teaching)
    longest = longest_backtick_run(_inline_layout(g, proof, ticks=0))
    body = _cap(_inline_layout(g, proof, ticks=max(3, longest + 1)), MAX_COMMENT_CHARS)
    return guard(body, fallback=lambda: _safe_inline(g, proof), where="inline_comment")


def _inline_layout(g: GatedFinding, proof: Proof | None, *, ticks: int) -> str:
    d = g.draft
    sev = severity_of(g)
    badge = SEVERITY_BADGE.get(sev, f"**{sev.title()}**")
    title = one_line(d.title, 160)
    if g.soften:
        title = f"Possible issue: {title}"
    lines = [f"{badge} · {code_span(_cat(g), 40)} · **{title}** · {confidence_label(d.confidence)}"]
    # the proof first: the quoted diff lines with path and line, always open
    lines += _evidence_lines(g, ticks)

    proof_inner: list[str] = []
    if proof is not None:
        visible, proof_inner = _proof_lines(proof, d.file_path, ticks)
        lines += visible

    lines += labelled("Why it matters", _sanitized_block(d.description, _WHY_CHARS))
    lines += _fix_lines(g, ticks)

    # secondary detail only: verifier note, tools, the proof test, raw metadata
    inner: list[str] = []
    if g.verifier.get("justification"):
        inner += labelled("Verifier", _sanitized_block(str(g.verifier["justification"]), 400))
    if g.verifier.get("corroboration"):
        signals = ", ".join(g.verifier["corroboration"])
        inner += ["", f"*Corroborated by static scan: {one_line(signals, 100)}*"]
    if g.provenance.get("static"):
        inner += ["", f"*Found by {one_line(provenance_label(g.provenance), 300)}*"]
    inner += proof_inner
    inner += ["", f"{code_span(g.external_key, 40)} · {_verdict_label(g)}"]
    lines += [
        "",
        "<details>",
        f"<summary>{_details_title(proof)}</summary>",
        *inner,
        "",
        "</details>",
    ]
    return "\n".join(lines)


def _details_title(proof: Proof | None) -> str:
    return "Test, verifier and details" if proof is not None else "Verifier and details"


# --- guard fallbacks (PR #43): every untrusted field in a code block ------------


def _label(g: GatedFinding) -> tuple[str, str, str]:
    """(badge icon, severity, category): Ido's own enums, trusted layout text."""
    sev = severity_of(g)
    return SEVERITY_DOT.get(sev, "•"), sev, _cat(g)


def footer(g: GatedFinding) -> str:
    """The last line of a finding: key, confidence, how it was verified."""
    return f"*{g.external_key} · {confidence_label(g.draft.confidence)} · {_verdict_label(g)}*"


def fenced(label: str, text: str, max_chars: int) -> list[str]:
    """Fallback layout for one untrusted field: a bold label, then the text as code."""
    return ["", f"**{label}**", "", fence_untrusted(text, max_chars)]


def _safe_inline(g: GatedFinding, proof: Proof | None = None) -> str:
    """The review comment with every untrusted field in a code block (guard fallback)."""
    d = g.draft
    icon, sev, cat = _label(g)
    soft = " · possible issue" if g.soften else ""
    lines = [f"{icon} **{sev.title()}**{soft} · {confidence_label(d.confidence)}"]
    lines += ["", fence_untrusted(d.title, 200)]
    lines += fenced("Category", cat, 40)
    lines += fenced("Where", _location(g), MAX_PATH_CHARS + 24)
    for e in evidence_quotes(d.evidence):
        lines += fenced("Evidence", e, MAX_EVIDENCE_CHARS)
    if proof is not None:
        lines += [
            "",
            "✅ **Proven:** test fails on this PR" if proof.failed else "🧪 *Not proven.*",
        ]
        lines += fenced("Test", proof.test_code, 1500)
        if proof.command:
            lines += fenced("Run it", proof.command, 300)
        if proof.output:
            lines += fenced("Output", proof.output[-1500:], 1500)
    lines += fenced("Why it matters", d.description, _WHY_CHARS)
    if d.suggested_fix.strip():
        lines += fenced("Suggested fix", d.suggested_fix, _FIX_CHARS)
    if g.verifier.get("justification"):
        lines += fenced("Verifier", str(g.verifier["justification"]), 400)
    if g.verifier.get("corroboration"):
        lines += fenced("Corroborated by static scan", ", ".join(g.verifier["corroboration"]), 100)
    if g.provenance.get("static"):
        lines += fenced("Found by", provenance_label(g.provenance), 300)
    lines += ["", fence_untrusted(f"{g.external_key} · {_verdict_label(g)}", 120)]
    return _cap("\n".join(lines), MAX_COMMENT_CHARS)


# --- summary -------------------------------------------------------------------


@dataclass(frozen=True)
class Receipt:
    """What a review cost: the last line of every summary (APPROVAL P0-4)."""

    findings: int
    cost_usd: float
    model: str
    seconds: float

    def line(self) -> str:
        if self.cost_usd <= 0:
            cost = "$0.000"
        elif self.cost_usd < 0.001:
            cost = "<$0.001"
        else:
            cost = f"${self.cost_usd:.3f}"
        noun = "finding" if self.findings == 1 else "findings"
        model = one_line(self.model or "n/a", 80)
        return f"{self.findings} {noun} · cost {cost} · model {model} · {self.seconds:.0f}s"


def receipt_model(models: list[str]) -> str:
    """Model names for the receipt: unique, in order; long lists shortened."""
    unique = list(dict.fromkeys(m for m in models if m))
    if not unique:
        return "n/a"
    if len(unique) <= 2:
        return " + ".join(unique)
    return f"{unique[0]} + {len(unique) - 1} more"


def severity_counts(postable: list[GatedFinding]) -> dict[str, int]:
    counts = {s: 0 for s in SEVERITY_ORDER}
    for g in postable:
        counts[severity_of(g)] = counts.get(severity_of(g), 0) + 1
    return counts


def _counts_cell(counts: dict[str, int]) -> str:
    return " · ".join(f"{SEVERITY_DOT.get(s, '')} {n} {s}" for s, n in counts.items() if n)


def _verdict(counts: dict[str, int]) -> str:
    for s in SEVERITY_ORDER:
        if counts.get(s):
            return _VERDICT[s]
    return "✅ Nothing found"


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
    receipt: Receipt | None = None,
    repo_full_name: str = "",
    head_sha: str = "",
) -> str:
    """The review body. A clean PR gets one line plus the receipt; otherwise a
    verdict table, one row per finding (linked to file:line, with its confidence)
    and collapsed notes.
    """
    counts = severity_counts(postable)

    # notes that limit what "nothing found" means: shown even on a clean PR
    caveats: list[str] = []
    if truncated:
        caveats.append("⚠️ The diff exceeded the review budget and was truncated.")
    if skipped:
        shown = ", ".join(code_span(path, 120) for path, _ in skipped[:8])
        more = f" and {len(skipped) - 8} more" if len(skipped) > 8 else ""
        caveats.append(f"Skipped (lockfiles/vendored/budget): {shown}{more}")
    if injection_flag:
        caveats.append(
            "🛡️ Instruction-like content was detected in PR text and ignored "
            "(untrusted-content policy)."
        )
    if categories_off_note:
        caveats.append(one_line(categories_off_note, 300))
    if coverage_note:
        caveats.append(_sanitized_block(coverage_note, 1500))

    # background notes: only when there is something to read anyway
    notes: list[str] = []
    if rejected_count:
        notes.append(
            f"{rejected_count} candidate finding(s) were produced but rejected or "
            "uncertain: not posted, stored for eval."
        )
    if static_line:
        notes.append(one_line(static_line, 300))
    notes.append(f"reviewer prompt {one_line(prompt_version, 40)} · {one_line(model_id, 80)}")

    lines: list[str] = []
    if degraded_note:
        lines += [f"> ⚠️ {one_line(degraded_note, 400)}", ""]
    if scope_note:
        lines += [f"*{one_line(scope_note, 400)}*", ""]

    if not postable and not still_open:
        lines.append(CLEAN_LINE)
        if caveats:
            lines += ["", *_details("Review details", caveats + notes)]
    else:
        lines += ["### 🔍 Ido review", ""]
        if postable:
            files = len({g.draft.file_path for g in postable})
            lines += [
                "| Verdict | Findings | Files |",
                "|:--|:--|:-:|",
                f"| {_verdict(counts)} | {_counts_cell(counts)} | {files} |",
                "",
                "| | Finding | Where | Confidence |",
                "|:-:|:--|:--|:-:|",
            ]
            for g in postable[:MAX_SUMMARY_ROWS]:
                d = g.draft
                title = one_line(d.title, 140)
                if g.soften:
                    title = f"Possible issue: {title}"
                where = blob_link(repo_full_name, head_sha, d.file_path, d.line_start, d.line_end)
                where = escape_table_pipes(where)  # a "|" in the path must not end the cell
                dot = SEVERITY_DOT.get(severity_of(g), "")
                conf = confidence_label(d.confidence)
                lines.append(f"| {dot} | {title} | {where} | {conf} |")
            if len(postable) > MAX_SUMMARY_ROWS:
                lines.append(f"| | and {len(postable) - MAX_SUMMARY_ROWS} more | | |")
        else:
            lines.append("No new findings on this commit.")
        if still_open:
            lines += [
                "",
                f"**Still open from earlier commits ({len(still_open)})**, not repeated here; "
                "resolve or dismiss them on their original comments:",
            ]
            for key, path, line, title in still_open[:10]:
                where = blob_link(repo_full_name, head_sha, path, line, line)
                lines.append(f"- {code_span(key, 40)} {where}: {one_line(title, 140)}")
            if len(still_open) > 10:
                lines.append(f"- and {len(still_open) - 10} more (see the dashboard)")
        if model_summary.strip():
            lines += ["", _sanitized_block(model_summary, 600)]
        lines += ["", *_details("Review details", caveats + notes)]

    if receipt is not None:
        lines += ["", "---", f"*{receipt.line()}*"]
    body = _cap("\n".join(lines).strip(), MAX_SUMMARY_CHARS)

    def safe() -> str:
        return _safe_summary(
            counts=counts,
            postable=postable,
            notes=[degraded_note, scope_note, coverage_note, static_line, categories_off_note],
            model_summary=model_summary,
            still_open=still_open or [],
            skipped=[path for path, _ in skipped[:8]],
            rejected_count=rejected_count,
            truncated=truncated,
            injection_flag=injection_flag,
            footer=f"reviewer prompt {prompt_version} · {model_id}",
            receipt=receipt,
        )

    links = summary_links(repo_full_name, head_sha, postable, still_open or [])
    return guard(body, links, fallback=safe, where="review_summary")


def summary_links(
    repo_full_name: str,
    head_sha: str,
    postable: list[GatedFinding],
    still_open: list[tuple[str, str, int, str]],
) -> list[str]:
    """The exact link targets ``format_summary`` builds: the render guard trusts these."""
    urls = [
        blob_url(repo_full_name, head_sha, g.draft.file_path, g.draft.line_start, g.draft.line_end)
        for g in postable[:MAX_SUMMARY_ROWS]
    ]
    urls += [blob_url(repo_full_name, head_sha, p, ln, ln) for _, p, ln, _ in still_open[:10]]
    return [u for u in urls if u]


def _safe_summary(
    *,
    counts: dict[str, int],
    postable: list[GatedFinding],
    notes: list[str],
    model_summary: str,
    still_open: list[tuple[str, str, int, str]],
    skipped: list[str],
    rejected_count: int,
    truncated: bool,
    injection_flag: bool,
    footer: str,
    receipt: Receipt | None,
) -> str:
    """The summary with every untrusted field in a code block (guard fallback)."""
    if not postable and not still_open:
        lines = [CLEAN_LINE]
    else:
        lines = ["### 🔍 Ido review", ""]
        if postable:
            lines.append(f"**{_verdict(counts)}** · {_counts_cell(counts)}")
            rows = [
                f"{severity_of(g)} · {confidence_label(g.draft.confidence)} · "
                f"{_location(g)} · {' '.join(g.draft.title.split())}"
                for g in postable[:MAX_SUMMARY_ROWS]
            ]
            if len(postable) > MAX_SUMMARY_ROWS:
                rows.append(f"and {len(postable) - MAX_SUMMARY_ROWS} more")
            lines += fenced("Findings", "\n".join(rows), 4000)
        else:
            lines.append("No new findings on this commit.")
        if still_open:
            rows = [f"{k} {p}:{ln} {' '.join(t.split())}" for k, p, ln, t in still_open[:10]]
            title = f"Still open from earlier commits ({len(still_open)})"
            lines += fenced(title, "\n".join(rows), 2000)
    if any(notes):
        lines += fenced("Notes", "\n".join(n for n in notes if n), 1500)
    if model_summary.strip():
        lines += fenced("Summary", model_summary, 600)
    if rejected_count:
        lines += ["", f"*{rejected_count} candidate finding(s) were rejected or uncertain.*"]
    if truncated:
        lines += ["", "*⚠️ The diff exceeded the review budget and was truncated.*"]
    if skipped:
        lines += fenced("Skipped (lockfiles/vendored/budget)", "\n".join(skipped), 800)
    if injection_flag:
        lines += ["", "*🛡️ Instruction-like content was detected in PR text and ignored.*"]
    lines += ["", fence_untrusted(footer, 200)]
    if receipt is not None:
        lines += ["", "---", "", fence_untrusted(receipt.line(), 300)]
    return _cap("\n".join(lines), MAX_SUMMARY_CHARS)


def _details(title: str, items: list[str]) -> list[str]:
    body: list[str] = [""]
    for item in items:
        if "\n" in item:  # a block of its own (coverage note)
            body += ["", item, ""]
        else:
            body.append(f"- {item}")
    return ["<details>", f"<summary>{title}</summary>", *body, "", "</details>"]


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

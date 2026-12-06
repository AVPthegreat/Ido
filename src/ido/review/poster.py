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
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import quote

from ido.github.client import GitHubClient
from ido.github.fake import FakeGitHubClient
from ido.github.sanitize import MAX_COMMENT_CHARS, sanitize_comment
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
_SUGGESTION_MAX_LINES = 15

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
# a fence line: up to 3 spaces, 3+ backticks or tildes, then an info string
_FENCE_LINE_RE = re.compile(r"^\s{0,3}(`{3,}|~{3,})([^`]*)$")
_BACKTICK_RUN_RE = re.compile(r"`+")


# --- small helpers -------------------------------------------------------------


def severity_of(g: GatedFinding) -> str:
    s = g.draft.severity
    return s.value if hasattr(s, "value") else str(s)


def _cat(g: GatedFinding) -> str:
    c = g.draft.category
    return c.value if hasattr(c, "value") else str(c)


def _verdict_label(g: GatedFinding) -> str:
    if g.provenance.get("authoritative"):
        return "static analysis (deterministic) + G0"
    verdict = g.verifier.get("verdict")
    if verdict == "CONFIRMED":
        return "verified: G0 + G2 CONFIRMED"
    if verdict == "PLAUSIBLE":
        return "verified: G0 + G2 PLAUSIBLE (possible issue)"
    return "verified by G0"


def _one_line(text: str, max_chars: int) -> str:
    """Untrusted text for a heading, a list item or a table cell: one line, pipes escaped."""
    out = sanitize_comment(" ".join(str(text).split()), max_chars=max_chars)
    out = " ".join(out.split())
    return out.replace("\\|", "|").replace("|", "\\|")


def _code_span(text: str, max_chars: int = 200) -> str:
    """Inline code for an untrusted path or key; backticks cannot break out."""
    clean = _CONTROL_RE.sub("", " ".join(str(text).split()))[:max_chars]
    longest = max((len(m) for m in _BACKTICK_RUN_RE.findall(clean)), default=0)
    ticks = "`" * (longest + 1)
    pad = " " if clean.startswith("`") or clean.endswith("`") else ""
    return f"{ticks}{pad}{clean}{pad}{ticks}"


def _fence(body: str, info: str = "") -> list[str]:
    """A fenced block whose fence is longer than any backtick run inside it."""
    clean = _CONTROL_RE.sub("", body).rstrip("\n")
    longest = max((len(m) for m in _BACKTICK_RUN_RE.findall(clean)), default=0)
    ticks = "`" * max(3, longest + 1)
    return [f"{ticks}{info}", clean, ticks]


def _balanced(text: str) -> str:
    """Close a code fence the model left open, so it cannot swallow our layout."""
    open_marker: str | None = None
    for line in text.splitlines():
        m = _FENCE_LINE_RE.match(line)
        if not m:
            continue
        marker, info = m.group(1), m.group(2).strip()
        if open_marker is None:
            open_marker = marker
        elif marker[0] == open_marker[0] and len(marker) >= len(open_marker) and not info:
            open_marker = None
    return text if open_marker is None else f"{text}\n{open_marker}"


def _sanitized_block(text: str, max_chars: int) -> str:
    return _balanced(sanitize_comment(text, max_chars=max_chars))


def _cap(text: str, limit: int) -> str:
    """Cut at a line boundary and close whatever we cut through (fence, details)."""
    if len(text) <= limit:
        return text
    cut = text[: limit - 40]
    cut = cut[: cut.rfind("\n")] if "\n" in cut else cut
    cut = _balanced(cut) + "\n\n*(truncated)*"
    opened = cut.count("<details>") - cut.count("</details>")
    if opened > 0:
        cut += "\n\n</details>" * opened
    return cut


def _lang(path: str) -> str:
    return _LANG_BY_EXT.get(path.rsplit(".", 1)[-1].lower(), "") if "." in path else ""


def _location(g: GatedFinding) -> str:
    d = g.draft
    lines = f"{d.line_start}" if d.line_end == d.line_start else f"{d.line_start}-{d.line_end}"
    return f"{d.file_path}:{lines}"


def blob_link(repo_full_name: str, head_sha: str, path: str, start: int, end: int) -> str:
    """Markdown link to file:line(s) at the reviewed commit; plain code when no repo/sha."""
    label = f"{path}:{start}" if end == start else f"{path}:{start}-{end}"
    span = _code_span(label)
    if not repo_full_name or not head_sha:
        return span
    anchor = f"#L{start}" if end == start else f"#L{start}-L{end}"
    url = (
        f"https://github.com/{quote(repo_full_name, safe='/')}/blob/"
        f"{quote(head_sha, safe='')}/{quote(path, safe='/')}{anchor}"
    )
    return f"[{span}]({url})"


# --- proof hook (P0-1, filled by the proof-carrying-findings work) ---------------


@dataclass(frozen=True)
class Proof:
    """A test Ido ran against the PR head. ``failed=True`` means the bug is proven."""

    failed: bool
    test_code: str
    command: str = ""
    language: str = ""
    output: str = ""


def _proof_lines(proof: Proof, path: str) -> tuple[list[str], list[str]]:
    """(visible lines, lines for inside the details block)."""
    if proof.failed:
        visible = ["", "✅ **Proven:** test fails on this PR"]
    else:
        visible = ["", "🧪 *Ido wrote a test for this; it passes, so this is not proven.*"]
    inner = ["", "**Test**", "", *_fence(proof.test_code, proof.language or _lang(path))]
    if proof.command:
        inner += ["", "**Run it**", "", *_fence(proof.command, "bash")]
    if proof.output:
        inner += ["", "**Output**", "", *_fence(proof.output[-1500:])]
    return visible, inner


# --- suggested fix -------------------------------------------------------------


def _split_fix(fix: str) -> tuple[str, str | None, str]:
    """(prose, code of the first fenced block or None, that block's info string)."""
    lines = fix.splitlines()
    for i, line in enumerate(lines):
        m = _FENCE_LINE_RE.match(line)
        if not m:
            continue
        marker, info = m.group(1), m.group(2).strip()
        for j in range(i + 1, len(lines)):
            close = _FENCE_LINE_RE.match(lines[j])
            if close and close.group(1)[0] == marker[0] and len(close.group(1)) >= len(marker):
                if close.group(2).strip():
                    continue
                prose = "\n".join(lines[:i] + lines[j + 1 :]).strip()
                return prose, "\n".join(lines[i + 1 : j]), info
        break
    return fix.strip(), None, ""


def _fix_lines(g: GatedFinding) -> list[str]:
    """The suggested fix: prose, then the first code block of the fix.

    A ```suggestion block (one click "Commit suggestion" on GitHub) is kept only
    when the fix itself is written as one AND it can replace exactly the line the
    comment is anchored to (a single-line finding, a short block). Any other code
    stays a plain code block, so a click never replaces the wrong lines.
    """
    d = g.draft
    if not d.suggested_fix.strip():
        return []
    prose, code, info = _split_fix(d.suggested_fix)
    out = ["", "**💡 Suggested fix**"]
    if prose:
        out += ["", _sanitized_block(prose, _FIX_CHARS)]
    if code is not None:
        n_lines = len(code.splitlines()) or 1
        can_suggest = (
            info == "suggestion" and d.line_start == d.line_end and n_lines <= _SUGGESTION_MAX_LINES
        )
        label = "suggestion" if can_suggest else (info if info != "suggestion" else "")
        out += ["", *_fence(code, label or _lang(d.file_path))]
    return out


# --- inline comment ------------------------------------------------------------


def format_inline_comment(
    g: GatedFinding,
    teaching: TeachingConfig | None = None,
    *,
    proof: Proof | None = None,
) -> str:
    """One finding as a GitHub inline comment (layout in docs/comments.md)."""
    if teaching is not None:
        from ido.teaching.comments import format_teaching_comment

        return format_teaching_comment(g, teaching)
    d = g.draft
    sev = severity_of(g)
    badge = SEVERITY_BADGE.get(sev, f"**{sev.title()}**")
    title = _one_line(d.title, 160)
    if g.soften:
        title = f"Possible issue: {title}"
    lines = [f"{badge} · {_code_span(_cat(g), 40)} · **{title}**"]

    proof_inner: list[str] = []
    if proof is not None:
        visible, proof_inner = _proof_lines(proof, d.file_path)
        lines += visible

    why = _sanitized_block(d.description, _WHY_CHARS)
    if "\n" in why:  # a list or code block must start its own paragraph
        lines += ["", "**Why it matters**", "", why]
    else:
        lines += ["", f"**Why it matters:** {why}"]
    lines += _fix_lines(g)

    inner: list[str] = []
    if d.evidence:
        quoted = "\n".join(_CONTROL_RE.sub("", e)[:300] for e in d.evidence[:4])
        inner += ["", "**Evidence**", "", *_fence(quoted, _lang(d.file_path))]
    if g.verifier.get("justification"):
        inner += [
            "",
            f"**Verifier:** {_sanitized_block(str(g.verifier['justification']), 400)}",
        ]
    if g.verifier.get("corroboration"):
        signals = ", ".join(g.verifier["corroboration"])
        inner += ["", f"*Corroborated by static scan: {_one_line(signals, 100)}*"]
    if g.provenance.get("static"):
        inner += ["", f"*Found by {_one_line(provenance_label(g.provenance), 300)}*"]
    inner += proof_inner
    inner += [
        "",
        f"{_code_span(g.external_key, 40)} · {_code_span(_location(g))} · "
        f"confidence {d.confidence:.2f} · {_verdict_label(g)}",
    ]
    lines += ["", "<details>", "<summary>Evidence and details</summary>", *inner, "", "</details>"]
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
        model = _one_line(self.model or "n/a", 80)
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
    verdict table, one row per finding (linked to file:line) and collapsed notes.
    """
    counts = severity_counts(postable)

    # notes that limit what "nothing found" means: shown even on a clean PR
    caveats: list[str] = []
    if truncated:
        caveats.append("⚠️ The diff exceeded the review budget and was truncated.")
    if skipped:
        shown = ", ".join(_code_span(path, 120) for path, _ in skipped[:8])
        more = f" and {len(skipped) - 8} more" if len(skipped) > 8 else ""
        caveats.append(f"Skipped (lockfiles/vendored/budget): {shown}{more}")
    if injection_flag:
        caveats.append(
            "🛡️ Instruction-like content was detected in PR text and ignored "
            "(untrusted-content policy)."
        )
    if categories_off_note:
        caveats.append(_one_line(categories_off_note, 300))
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
        notes.append(_one_line(static_line, 300))
    notes.append(f"reviewer prompt {_one_line(prompt_version, 40)} · {_one_line(model_id, 80)}")

    lines: list[str] = []
    if degraded_note:
        lines += [f"> ⚠️ {_one_line(degraded_note, 400)}", ""]
    if scope_note:
        lines += [f"*{_one_line(scope_note, 400)}*", ""]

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
                "| | Finding | Where |",
                "|:-:|:--|:--|",
            ]
            for g in postable[:MAX_SUMMARY_ROWS]:
                d = g.draft
                title = _one_line(d.title, 140)
                if g.soften:
                    title = f"Possible issue: {title}"
                where = blob_link(repo_full_name, head_sha, d.file_path, d.line_start, d.line_end)
                lines.append(f"| {SEVERITY_DOT.get(severity_of(g), '')} | {title} | {where} |")
            if len(postable) > MAX_SUMMARY_ROWS:
                lines.append(f"| | and {len(postable) - MAX_SUMMARY_ROWS} more | |")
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
                lines.append(f"- {_code_span(key, 40)} {where}: {_one_line(title, 140)}")
            if len(still_open) > 10:
                lines.append(f"- and {len(still_open) - 10} more (see the dashboard)")
        if model_summary.strip():
            lines += ["", _sanitized_block(model_summary, 600)]
        lines += ["", *_details("Review details", caveats + notes)]

    if receipt is not None:
        lines += ["", "---", f"*{receipt.line()}*"]
    return _cap("\n".join(lines).strip(), MAX_SUMMARY_CHARS)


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

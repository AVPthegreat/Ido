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

import httpx

from ido.github.client import GitHubClient, GitHubError
from ido.github.fake import FakeGitHubClient
from ido.github.render_guard import check, fence_untrusted, guard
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
    split_fences,
)
from ido.proof.runners import (
    DEFAULT_POSTED_IMAGE_PYTHON,
    PYTHON_IMAGE_BUILD,
    is_contained_command,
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
# a degraded review (the AI stage did not run) is never an all-clear (red team,
# docs/BREAK_REPORT.md: the ⚠️ note was followed by the ✅ line above)
DEGRADED_CLEAN_LINE = (
    "ℹ️ No findings from the checks that completed. Part of the review did not run, "
    "so this is not an all-clear."
)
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
    if g.proof.get("status") == "proven":
        return "PROVEN by a failing test"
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


def _cap(text: str, limit: int, keep: str = "") -> str:
    """At most ``limit`` characters, cut at a line boundary: the partial line is
    dropped, then whatever the cut went through (a fence, ``<details>``) is
    closed. Never a hard slice: a slice can leave a code span or fence open,
    and the quoted text after it would render as live markdown.

    ``keep`` (the comment's finding-key footer, Ido's own text) is appended as
    its own last block whenever the text has to be cut, so a cut never removes
    it: ``comment_key`` reads it from the end of the comment."""
    if len(text) <= limit:
        return text
    if keep:
        return _cap(text, max(0, limit - len(keep) - 2)) + "\n\n" + keep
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
    body = _cap(
        _inline_layout(g, proof, ticks=max(3, longest + 1)), MAX_COMMENT_CHARS, keep=_key_line(g)
    )
    return guard(body, fallback=lambda: _safe_inline(g, proof), where="inline_comment")


def _inline_layout(g: GatedFinding, proof: Proof | None, *, ticks: int) -> str:
    d = g.draft
    sev = severity_of(g)
    badge = SEVERITY_BADGE.get(sev, f"**{sev.title()}**")
    proven = g.proof.get("status") == "proven"  # #38: proved in the review run
    if proven:
        badge += PROVEN_BADGE
    title = one_line(d.title, 160)
    if g.soften and not proven:
        title = f"Possible issue: {title}"
    lines = [f"{badge} · {code_span(_cat(g), 40)} · **{title}** · {confidence_label(d.confidence)}"]
    # the proof first: the quoted diff lines with path and line, always open
    lines += _evidence_lines(g, ticks)
    if proven:
        lines += ["", proof_block(g.proof, ticks=ticks)]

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
    inner += ["", _key_line(g)]
    lines += [
        "",
        "<details>",
        f"<summary>{_details_title(proof)}</summary>",
        *inner,
        "",
        "</details>",
    ]
    return "\n".join(lines)


def _key_line(g: GatedFinding) -> str:
    """The footer ``comment_key`` reads: "`F-1` · verified: G0 + G2 CONFIRMED"."""
    return f"{code_span(g.external_key, 40)} · {_verdict_label(g)}"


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
    if g.proof.get("status") == "proven":
        lines += ["", "✅ **PROVEN** by a failing test (the test is on the Ido dashboard)."]
    lines += fenced("Why it matters", d.description, _WHY_CHARS)
    if d.suggested_fix.strip():
        lines += fenced("Suggested fix", d.suggested_fix, _FIX_CHARS)
    if g.verifier.get("justification"):
        lines += fenced("Verifier", str(g.verifier["justification"]), 400)
    if g.verifier.get("corroboration"):
        lines += fenced("Corroborated by static scan", ", ".join(g.verifier["corroboration"]), 100)
    if g.provenance.get("static"):
        lines += fenced("Found by", provenance_label(g.provenance), 300)
    key_block = fence_untrusted(f"{g.external_key} · {_verdict_label(g)}", 120)
    lines += ["", key_block]
    return _cap("\n".join(lines), MAX_COMMENT_CHARS, keep=key_block)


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


_PROOF_FENCE_LANG = {"python": "python", "javascript": "js", "typescript": "ts"}
MAX_PROOF_TEST_CHARS = 1600


def failure_lines(proof: dict, limit: int = 3) -> list[str]:
    """`test: ExcType: message` for the failing tests, safe inside a text fence."""
    out: list[str] = []
    for rec in proof.get("tests") or []:
        if not isinstance(rec, dict) or rec.get("outcome") != "failed":
            continue
        message = (str(rec.get("message", "")).strip().splitlines() or [""])[0]
        text = f"{rec.get('test', '')}: {rec.get('exc_type', '')}: {message}"
        text = " ".join(text.replace("`", "'").split())
        out.append(sanitize_comment(text, max_chars=240))
        if len(out) >= limit:
            break
    return out or ["(no failure record)"]


def proof_block(proof: dict, *, ticks: int = 3) -> str:
    """The test that proves a finding, and the one line that reproduces it.

    The test is model-written: it is shown in a code fence only (never as
    markdown) and a test that would break out of the fence is not shown.
    Only a Python test inside the postable grammar (ido.proof.vet,
    proof["shareable"] is True) is shown at all; for any other, and for every
    JavaScript / TypeScript test, the comment carries the failure output only
    and points to the dashboard, where the test is stored.
    """
    # integration with #40/#43: every fence is ``fence()`` (longer than any
    # backtick run inside, at least ``ticks``), every PR/model value a code
    # span or one_line, so nothing in the block can open or close markup
    code = str(proof.get("test_code", "")).rstrip()
    filename = code_span(str(proof.get("test_file", "")), 80)
    command = str(proof.get("command", "")).strip()  # shown only if is_contained_command
    head = code_span(str(proof.get("head_sha", ""))[:7], 10)
    exc = one_line(str(proof.get("expected_exception", "")), 60)
    control = proof.get("control") or {}
    base_sha = str(control.get("base_sha", ""))[:7]
    base = code_span(base_sha, 10)
    if control.get("outcome") == "passed_on_base" and base_sha:
        where = f"fails on the PR head ({head}) with {exc} and passes on the base ({base})"
    elif control.get("outcome") == "no_base_code_path":
        where = f"fails on the PR head ({head}) with {exc} (the code is new in this PR)"
    else:
        where = f"fails on the PR head ({head}), with {exc}"
    lines = [f"**Proof**: this test {where}."]
    ticks = max(3, ticks)

    def block(body: str, info: str) -> list[str]:
        return [*fence(body, info, min_ticks=ticks)]

    if proof.get("language") != "python":
        # JS / TS proof test code is never posted (6 Dec 2026)
        lines.append("Failure output:")
        lines += block("\n".join(failure_lines(proof)), "text")
        lines.append("*Test available in the Ido dashboard.*")
        return "\n".join(lines).strip()
    if proof.get("shareable") is not True:
        lines.append("Failure output:")
        lines += block("\n".join(failure_lines(proof)), "text")
        lines.append(
            "*The test is not shown here: it is outside the small grammar Ido allows for posted "
            "tests. It is stored with the finding and available on request in the Ido "
            "dashboard.*"
        )
        return "\n".join(lines).strip()
    if not is_contained_command(command):
        # only the containerised command is ever posted (never a bare test run)
        lines.append("Failure output:")
        lines += block("\n".join(failure_lines(proof)), "text")
        why = (
            "the repository ships its own pytest, conftest.py or interpreter start-up "
            "files, so no run command is posted"
            if proof.get("command_withheld")
            else "no run command is available for it"
        )
        lines.append(f"*(test available in the Ido dashboard; {why})*")
        return "\n".join(lines).strip()
    if code and "```" not in code and len(code) <= MAX_PROOF_TEST_CHARS:
        lines += block(code, _PROOF_FENCE_LANG.get(str(proof.get("language")), ""))
    else:
        lines.append("*(test too long to show here: see the finding on the Ido dashboard)*")
    lines.append(
        "**Review the test before running it.** "
        f"Save it as {filename} at the repository root, then run it in a throwaway "
        "container (no network, the repository mounted read-only):"
    )
    lines += block(command, "sh")
    if proof.get("language") == "python" and f" {DEFAULT_POSTED_IMAGE_PYTHON} " in command:
        lines.append(
            "The image needs Python with pytest; build it once (this step uses the network):"
        )
        lines += block(PYTHON_IMAGE_BUILD, "sh")
    lines.append("It passes once the bug is fixed.")
    return "\n".join(lines).strip()


PROOF_MARKER = "<!-- ido-proof -->"  # render_guard.LAYOUT_TAGS allows exactly this
PROVEN_BADGE = " · ✅ PROVEN"
UNKNOWN_HEAD = "?"  # proof["stale_head"] when the PR head could not be read
# the badge, with or without the "on commit <sha>" label of a stale-head proof
_BADGE_RE = re.compile(r" · ✅ PROVEN(?: on commit `?[0-9a-fA-F]{4,40}`?)?")


def _short(sha: object) -> str:
    """A short sha for text inside a code span the caller writes (hex only)."""
    return re.sub(r"[^0-9a-fA-F?]", "", str(sha or "")[:7])


def stale_note(proof: dict) -> str:
    """One line for a proof whose PR moved on: proof["stale_head"] is the PR's
    head when the comment was edited, newer than the reviewed proof["head_sha"].
    '' when the proof is current."""
    now = str(proof.get("stale_head") or "")
    if not now:
        return ""
    status = "Proven" if proof.get("status") == "proven" else "Checked"
    if now == UNKNOWN_HEAD:
        return (
            f"*{status} on commit `{_short(proof.get('head_sha'))}`. Ido could not check "
            "whether the PR has newer commits.*"
        )
    return (
        f"*{status} on commit `{_short(proof.get('head_sha'))}`. The PR has newer commits "
        f"(now `{_short(now)}`); this proof was not re-run on them.*"
    )


def proof_result_section(proof: dict) -> str:
    """What the deferred proof job adds to a posted comment: the proof block for
    a PROVEN finding, one line for a not-proven one, '' for anything else (an
    error, a skip or a timeout leaves the comment exactly as posted)."""
    status = proof.get("status")
    note = stale_note(proof)
    lead = f"{note}\n\n" if note else ""
    if status == "proven":
        return lead + proof_block(proof)
    if status == "not_proven":
        head = sanitize_comment(str(proof.get("head_sha", ""))[:7], max_chars=10)
        why = sanitize_comment(str(proof.get("reason", "")), max_chars=200)
        return lead + (
            f"*Proof: not proven. Ido's test did not fail on the PR head (`{head}`)"
            + (f": {why}" if why else "")
            + ". The finding stands as reviewed.*"
        )
    return ""


def with_proof_result(body: str, proof: dict) -> str:
    """The posted comment `body` updated with a proof result (idempotent: an
    earlier proof section is replaced). '' when there is nothing to show."""
    section = proof_result_section(proof)
    if not section:
        return ""
    base = body.split(f"\n\n{PROOF_MARKER}", 1)[0].split(PROOF_MARKER, 1)[0].rstrip()
    first, sep, rest = base.partition("\n")
    first = _BADGE_RE.sub("", first)
    if proof.get("status") == "proven":
        badge = PROVEN_BADGE
        if proof.get("stale_head"):
            # the PR moved on: never shown as if proven on the current code
            badge += f" on commit `{_short(proof.get('head_sha'))}`"
        sev_badge = next((b for b in SEVERITY_BADGE.values() if first.startswith(b)), "")
        if sev_badge:  # #40's layout: "🟠 **High** · `cat` · **title** · 90% confident"
            first = sev_badge + badge + first[len(sev_badge) :]
        elif first.startswith("**") and "** — " in first:  # teaching / older layout
            first = first.replace("** — ", f"{badge}** — ", 1)
    base = first + sep + rest
    tail = f"\n\n{PROOF_MARKER}\n{section}"
    # cut at a line, closing what the cut went through (never a hard slice);
    # the finding-key footer survives the cut, so a later edit still finds it
    found = _key_footer(base)
    keep = found[1] if found else ""
    base = _cap(base, max(0, MAX_COMMENT_CHARS - len(tail)), keep=keep)
    out = base + tail
    if len(out) > MAX_COMMENT_CHARS:
        out = base + f"\n\n{PROOF_MARKER}\n" + _cap(section, MAX_COMMENT_CHARS - len(base) - 30)
    # the edited body is checked like any comment (the client checks again);
    # anything live falls back to the proof section as plain text
    plain = base + f"\n\n{PROOF_MARKER}\n" + fence_untrusted(section, 1500)
    # a teaching comment's own concept link stays trusted (the client re-checks with it)
    return guard(out, own_concept_links(base), fallback=plain, where="proof_comment_edit")


_CONCEPT_LINE_RE = re.compile(
    r"\*\*Concept: (?P<title>[^*\n]+)\.\*\* [^\n]* \[Learn more\]\((?P<url>https://[^\s()<>]+)\)"
)


def own_concept_links(body: str) -> list[str]:
    """The "[Learn more](...)" link of a teaching comment's concept line, found
    in a posted comment so an edit keeps it trusted. Only a whole line outside
    any code block counts, of the exact form ``format_teaching_comment`` writes,
    naming a glossary concept, with a https link ending in that concept's id
    (``concept_link``). The sanitizer removes every link from model text, so
    only the layout can have written it."""
    from ido.teaching.glossary import glossary

    titles = {c.title: c.id for c in glossary().concepts}
    out: list[str] = []
    for is_code, line in split_fences(body):
        m = None if is_code else _CONCEPT_LINE_RE.fullmatch(line.strip())
        if m is None:
            continue
        cid = titles.get(m.group("title"))
        if cid is not None and m.group("url").endswith(cid):
            out.append(m.group("url"))
    return out


def proofs_pending_line(n: int) -> str:
    return (
        f"*Proof tests for {n} serious finding(s) are running in a "
        "sandbox; each comment is updated when its proof finishes.*"
    )


_PENDING_RE = re.compile(
    r"\*Proof tests for \d+ serious finding\(s\) are running in a sandbox; "
    r"each comment is updated when its proof finishes\.\*"
)


def proofs_final_line(
    *, proven: int, total: int, not_run: int = 0, stale_sha: str = "", head_sha: str = ""
) -> str:
    """The summary line that replaces the "proofs are running" one when the
    proof job ends, e.g. "Proof tests finished: 2 of 3 proven." """
    line = f"*Proof tests finished: {proven} of {total} proven."
    if not_run:
        line += f" {not_run} not run (the proof time budget ran out); left as posted."
    if stale_sha == UNKNOWN_HEAD:
        line += f" Run on commit `{_short(head_sha)}`; Ido could not check the PR head."
    elif stale_sha:
        line += (
            f" Proven on commit `{_short(head_sha)}`; the PR has newer commits "
            f"(now `{_short(stale_sha)}`)."
        )
    return line + "*"


def proofs_failed_line() -> str:
    return "*Proof tests did not finish; every finding stays exactly as posted.*"


def proofs_cancelled_line(why: str) -> str:
    """The summary line of a proof job cancelled before it ran (`why` is a
    fixed server-side reason such as "the server is paused")."""
    reason = sanitize_comment(why, max_chars=120)
    return f"*Proof tests were cancelled ({reason}); every finding stays exactly as posted.*"


def with_proofs_final(summary: str, final_line: str) -> str:
    """`summary` with its "proofs are running" line replaced by `final_line`;
    '' when the summary has no such line (nothing to edit)."""
    if not _PENDING_RE.search(summary):
        return ""
    # the summary was guarded when posted and final_line is built from
    # numbers and hex shas only: substitute, do not re-sanitize
    out = _PENDING_RE.sub(lambda _m: final_line, summary, count=1)
    if len(out) > MAX_SUMMARY_CHARS:
        out = _cap(out, MAX_SUMMARY_CHARS)
    # the summary's own blob links stay trusted (the client re-checks with them);
    # if anything else would render live, the summary is left as posted
    links = own_blob_links(out)
    if check(out, links):
        return ""
    return guard(out, links, where="review_summary_edit")


_OWN_BLOB_LINK_RE = re.compile(
    r"\]\((https://github\.com/[A-Za-z0-9_.%/-]+/blob/[0-9a-fA-F]{7,64}/[^\s()]*)\)"
)


def own_blob_links(summary: str) -> list[str]:
    """The github.com blob links ``format_summary`` writes (``blob_url``), found in a
    stored summary, so an edit of it keeps them trusted. The sanitizer removes
    every link from model text, so only the layout can have written these."""
    return _OWN_BLOB_LINK_RE.findall(summary)


_FOOTER_RE = re.compile(
    r"\*?(?P<tick>`?)(?P<key>[A-Za-z0-9_.:-]{1,40})(?P=tick) · "
    r"(?:confidence \d|\d{1,3}% confident|verified|static analysis|PROVEN)[^`*\[\]<>\n]*\*?"
)
# layout lines that may follow the footer (closing the details block, a cut)
_AFTER_FOOTER = frozenset({"", "</details>", TRUNCATED_NOTE})


def _key_footer(body: str) -> tuple[str, str] | None:
    """(finding key, the footer exactly as the layout writes it) of a posted
    inline comment, or None when there is no single, unambiguous footer.

    The footer is the comment's last block (``_cap`` keeps it there; only
    "</details>" may follow it): "`F-1` · verified: ..." (#40), "*F-1 ·
    verified ...*" (teaching), "*F-1 · confidence 0.90 · ...*" (older), or a
    code block holding "F-1 · verified ..." (the guard's fallback). A
    footer-looking line anywhere else outside a code block (model text) with a
    different key makes the comment ambiguous: None. Inside code blocks only
    the last block counts."""
    head = body.split(PROOF_MARKER, 1)[0]
    chunks = split_fences(head)
    while chunks and not chunks[-1][0] and chunks[-1][1].strip() in _AFTER_FOOTER:
        chunks.pop()
    if not chunks:
        return None
    is_code, last = chunks[-1]
    m = _FOOTER_RE.fullmatch(last.strip())
    if m is None:
        return None
    key = m.group("key")
    for code, line in chunks[:-1]:
        other = None if code else _FOOTER_RE.fullmatch(line.strip())
        if other is not None and other.group("key") != key:
            return None
    keep = fence_untrusted(last.strip(), 120) if is_code else last.strip()
    return key, keep


def comment_key(body: str) -> str | None:
    """The finding key of a posted inline comment, read from its footer (see
    ``_key_footer``). Only a fallback: the review records each finding's
    GitHub comment id when it posts (``inline_comment_ids``), and the proof
    job edits by that id. Anything after the proof marker is ignored."""
    found = _key_footer(body)
    return found[0] if found else None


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
    proofs_pending: int = 0,
    money_line: str = "",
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
        lines.append(DEGRADED_CLEAN_LINE if degraded_note else CLEAN_LINE)
        if money_line:
            # built by ido.moneyguard: PR paths/titles via code_span()/one_line()
            lines += ["", money_line]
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
            proven = sum(1 for g in postable if g.proof.get("status") == "proven")
            if proven:  # #38
                lines += ["", f"✅ {proven} PROVEN by a failing test."]
            if proofs_pending:  # #38: replaced by the proof job's final line
                lines += ["", proofs_pending_line(proofs_pending)]
        else:
            lines.append("No new findings on this commit.")
        if money_line:
            lines += ["", money_line]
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
            degraded=bool(degraded_note),
            model_summary=model_summary,
            still_open=still_open or [],
            skipped=[path for path, _ in skipped[:8]],
            rejected_count=rejected_count,
            truncated=truncated,
            injection_flag=injection_flag,
            footer=f"reviewer prompt {prompt_version} · {model_id}",
            receipt=receipt,
            proofs_pending=proofs_pending,
            money_line=money_line,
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
    proofs_pending: int = 0,
    money_line: str = "",
    degraded: bool = False,
) -> str:
    """The summary with every untrusted field in a code block (guard fallback)."""
    if not postable and not still_open:
        lines = [DEGRADED_CLEAN_LINE if degraded else CLEAN_LINE]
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
            if proofs_pending:  # plain text, so the proof job can still replace it
                lines += ["", proofs_pending_line(proofs_pending)]
        else:
            lines.append("No new findings on this commit.")
        if still_open:
            rows = [f"{k} {p}:{ln} {' '.join(t.split())}" for k, p, ln, t in still_open[:10]]
            title = f"Still open from earlier commits ({len(still_open)})"
            lines += fenced(title, "\n".join(rows), 2000)
    if money_line:  # #41, fenced like every other field here
        lines += fenced("Money / data risk", money_line, 1500)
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
    commit_id: str = "",
) -> PostOutcome:
    resp = client.post_review(
        repo_full_name,
        pr_number,
        body=summary,
        comments=[{"path": path, "line": line, "body": body} for path, line, body in inline],
        commit_id=commit_id,
    )
    return PostOutcome(posted=True, review_id=int(resp.get("id", 0)))


def inline_comment_ids(
    client: GitHubClient | FakeGitHubClient,
    *,
    repo_full_name: str,
    pr_number: int,
    review_id: int,
    posted: list[tuple[str, int, str, str]],  # (path, line, body, finding key), as posted
) -> dict[str, int]:
    """Finding key -> GitHub id of its inline comment, read right after posting.

    GitHub lists a review's comments in the order they were sent. The ids are
    used only when the list matches what was posted one for one (same count,
    same path and line at each position); anything else returns {} and the proof job
    falls back to the comment footer (``comment_key``). Never raises."""
    if not posted or not review_id:
        return {}
    try:
        listed = client.list_review_comments(repo_full_name, pr_number, review_id)
    except (GitHubError, httpx.HTTPError):
        return {}
    if len(listed) != len(posted):
        return {}
    out: dict[str, int] = {}
    for c, (path, line, _body, key) in zip(listed, posted, strict=True):
        cid = c.get("id")
        listed_line = c.get("line") if c.get("line") is not None else c.get("original_line")
        if c.get("path") != path or listed_line != line or not isinstance(cid, int) or key in out:
            return {}
        out[key] = cid
    return out

"""Poster: publishes one summary + budgeted inline comments, all sanitized.

Pure code, no LLM (plan 8.3). Idempotency: the caller checks the partial
unique index (one posted review per PR+commit) before calling; inline
comments are built only from gate-passed findings within the budget.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ido.github.client import GitHubClient
from ido.github.fake import FakeGitHubClient
from ido.github.sanitize import MAX_COMMENT_CHARS, sanitize_comment
from ido.proof.runners import (
    DEFAULT_POSTED_IMAGE_PYTHON,
    PYTHON_IMAGE_BUILD,
    is_contained_command,
)
from ido.static_analysis.fusion import provenance_label
from ido.teaching.config import TeachingConfig
from ido.verify.gate import GatedFinding

_SEVERITY_ICON = {"critical": "🚨", "high": "⚠️", "medium": "◈", "low": "•"}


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


def format_inline_comment(g: GatedFinding, teaching: TeachingConfig | None = None) -> str:
    if teaching is not None:
        from ido.teaching.comments import format_teaching_comment

        return format_teaching_comment(g, teaching)
    d = g.draft
    icon = _SEVERITY_ICON.get(d.severity.value if hasattr(d.severity, "value") else d.severity, "•")
    sev = d.severity.value if hasattr(d.severity, "value") else str(d.severity)
    cat = d.category.value if hasattr(d.category, "value") else str(d.category)
    proven = g.proof.get("status") == "proven"
    title_prefix = "Possible issue — " if g.soften and not proven else ""
    badge = " · ✅ PROVEN" if proven else ""
    lines = [
        f"**{icon} {sev.upper()} · {cat}{badge}** — {title_prefix}{d.title}",
        "",
        sanitize_comment(d.description, max_chars=1200 if proven else 1500),
    ]
    if proven:
        lines += ["", proof_block(g.proof)]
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


def proof_block(proof: dict) -> str:
    """The test that proves a finding, and the one line that reproduces it.

    The test is model-written: it is shown in a code fence only (never as
    markdown) and a test that would break out of the fence is not shown.
    Only a Python test inside the postable grammar (ido.proof.vet,
    proof["shareable"] is True) is shown at all; for any other, and for every
    JavaScript / TypeScript test, the comment carries the failure output only
    and points to the dashboard, where the test is stored.
    """
    code = str(proof.get("test_code", "")).rstrip()
    filename = sanitize_comment(str(proof.get("test_file", "")), max_chars=80)
    command = str(proof.get("command", "")).strip()  # shown only if is_contained_command
    head = sanitize_comment(str(proof.get("head_sha", ""))[:7], max_chars=10)
    exc = sanitize_comment(str(proof.get("expected_exception", "")), max_chars=60)
    control = proof.get("control") or {}
    base = sanitize_comment(str(control.get("base_sha", ""))[:7], max_chars=10)
    if control.get("outcome") == "passed_on_base" and base:
        where = f"fails on the PR head (`{head}`) with {exc} and passes on the base (`{base}`)"
    elif control.get("outcome") == "no_base_code_path":
        where = f"fails on the PR head (`{head}`) with {exc} (the code is new in this PR)"
    else:
        where = f"fails on the PR head (`{head}`), with {exc}"
    lines = [f"**Proof**: this test {where}."]
    if proof.get("language") != "python":
        # JS / TS proof test code is never posted (6 Dec 2026)
        lines.append("Failure output:")
        lines += ["```text", *failure_lines(proof), "```"]
        lines.append("*Test available in the Ido dashboard.*")
        return "\n".join(lines)
    if proof.get("shareable") is not True:
        lines.append("Failure output:")
        lines += ["```text", *failure_lines(proof), "```"]
        lines.append(
            "*The test is not shown here: it is outside the small grammar Ido allows for posted "
            "tests. It is stored with the finding and available on request in the Ido "
            "dashboard.*"
        )
        return "\n".join(lines)
    if not is_contained_command(command):
        # only the containerised command is ever posted (never a bare test run)
        lines.append("Failure output:")
        lines += ["```text", *failure_lines(proof), "```"]
        why = (
            "the repository ships its own pytest, conftest.py or interpreter start-up "
            "files, so no run command is posted"
            if proof.get("command_withheld")
            else "no run command is available for it"
        )
        lines.append(f"*(test available in the Ido dashboard; {why})*")
        return "\n".join(lines)
    if code and "```" not in code and len(code) <= MAX_PROOF_TEST_CHARS:
        fence = _PROOF_FENCE_LANG.get(str(proof.get("language")), "")
        lines += [f"```{fence}", code, "```"]
    else:
        lines.append("*(test too long to show here: see the finding on the Ido dashboard)*")
    lines.append(
        "**Review the test before running it.** "
        f"Save it as `{filename}` at the repository root, then run it in a throwaway "
        "container (no network, the repository mounted read-only):"
    )
    lines += ["```sh", command, "```"]
    if proof.get("language") == "python" and f" {DEFAULT_POSTED_IMAGE_PYTHON} " in command:
        lines.append(
            "The image needs Python with pytest; build it once (this step uses the network):"
        )
        lines += ["```sh", PYTHON_IMAGE_BUILD, "```"]
    lines.append("It passes once the bug is fixed.")
    return "\n".join(lines)


PROOF_MARKER = "<!-- ido-proof -->"
PROVEN_BADGE = " · ✅ PROVEN"
UNKNOWN_HEAD = "?"  # proof["stale_head"] when the PR head could not be read
# the badge, with or without the "on commit <sha>" label of a stale-head proof
_BADGE_RE = re.compile(r" · ✅ PROVEN(?: on commit `?[0-9a-fA-F]{4,40}`?)?")


def _short(sha: object) -> str:
    return sanitize_comment(str(sha or "")[:7], max_chars=10)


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
    if proof.get("status") == "proven" and first.startswith("**") and "** — " in first:
        badge = PROVEN_BADGE
        if proof.get("stale_head"):
            # the PR moved on: never shown as if proven on the current code
            badge += f" on commit `{_short(proof.get('head_sha'))}`"
        first = first.replace("** — ", f"{badge}** — ", 1)
    base = first + sep + rest
    tail = f"\n\n{PROOF_MARKER}\n{section}"
    room = MAX_COMMENT_CHARS - len(tail)
    if len(base) > room:
        base = base[: max(0, room - 2)].rstrip() + " …"
    return (base + tail)[:MAX_COMMENT_CHARS]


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
    # the summary was sanitized when posted and final_line is built from
    # numbers and sanitized shas only: substitute, do not re-sanitize
    return _PENDING_RE.sub(lambda _m: final_line, summary, count=1)[:MAX_COMMENT_CHARS]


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
    proofs_pending: int = 0,
) -> str:
    counts: dict[str, int] = {}
    for g in postable:
        sev = (
            g.draft.severity.value if hasattr(g.draft.severity, "value") else str(g.draft.severity)
        )
        counts[sev] = counts.get(sev, 0) + 1

    proven = sum(1 for g in postable if g.proof.get("status") == "proven")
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
            + f"** — {len(postable)} verified finding(s) below"
            + (f", {proven} PROVEN by a failing test." if proven else ".")
        )
        if proofs_pending:
            lines.append("\n" + proofs_pending_line(proofs_pending))
    elif still_open:
        lines.append("No new findings on this commit.")
    else:
        lines.append("No verified findings. 🎉")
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

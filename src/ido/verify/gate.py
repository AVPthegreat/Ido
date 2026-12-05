"""Verification gate G0 — deterministic checks, no LLM (plan Section 9).

Invariant: a finding is postable only if gate_status=passed, and every check
result is recorded in gate_checks. Rejected findings are stored, not posted —
they are the eval goldmine for precision tuning.

Checks:
  file_in_diff         — the file must exist in the reviewed diff
  anchor_in_hunk       — [line_start, line_end] must sit inside one changed
                         hunk's new side (GitHub can only anchor there)
  evidence_in_hunk     — every quoted evidence string must appear in the
                         file's changed hunks (whitespace-normalised); an
                         invented quote is rejected as hallucinated evidence
  confidence_threshold — calibrated self-report must clear the floor
  nitpick_suppression  — style/low findings are default-off noise
  duplicate_claim      — same file, overlapping lines, similar claim → keep one
  comment_budget       — beyond max_inline, passed but not posted (warn)
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from ido.core.ids import short_id
from ido.db.models import CheckResult, FindingCategory, FindingSeverity
from ido.llm.schema import FindingDraft
from ido.review.diffmodel import FileDiff
from ido.verify.evidence import check_evidence

_SEVERITY_ORDER = {
    FindingSeverity.critical: 0,
    FindingSeverity.high: 1,
    FindingSeverity.medium: 2,
    FindingSeverity.low: 3,
}

_WORD_RE = re.compile(r"[a-z0-9]+")


def _claim_words(text: str) -> set[str]:
    return set(_WORD_RE.findall(text.lower()))


def _claims_similar(a: str, b: str) -> bool:
    """Jaccard >= 0.6, or one claim's words contain the other's (len >= 4)."""
    wa, wb = _claim_words(a), _claim_words(b)
    if not wa or not wb:
        return False
    union = wa | wb
    jaccard = len(wa & wb) / len(union)
    if jaccard >= 0.6:
        return True
    if len(wa) >= 4 and wa <= wb:
        return True
    return bool(len(wb) >= 4 and wb <= wa)


def _ranges_near(s1: int, e1: int, s2: int, e2: int, slack: int = 3) -> bool:
    return s1 <= e2 + slack and s2 <= e1 + slack


@dataclass
class CheckRecord:
    check_name: str
    result: CheckResult
    detail: dict = field(default_factory=dict)


@dataclass
class GatedFinding:
    draft: FindingDraft
    external_key: str
    checks: list[CheckRecord] = field(default_factory=list)
    gate_status: str = "pending"  # passed | rejected | uncertain
    rejection_reason: str | None = None
    hunk_header: str = ""
    # G2 verifier output (multi pipeline): {verdict, justification}
    verifier: dict = field(default_factory=dict)
    soften: bool = False  # PLAUSIBLE findings post with softer wording
    # Static/LLM fusion (static_analysis/fusion.py): who found it. Empty for a
    # plain LLM finding; {"sources": [...], "static": {...}} when a static tool
    # is the authority. Set only by code, never parsed from model output.
    provenance: dict = field(default_factory=dict)
    # proof-carrying findings (ido.proof): {"status": "proven", "test_code",
    # "command", ...} once the proof stage ran on this finding; set only by code
    proof: dict = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.gate_status == "passed"


@dataclass
class GateResult:
    gated: list[GatedFinding]

    @property
    def postable(self) -> list[GatedFinding]:
        return sorted(
            [g for g in self.gated if g.passed],
            key=lambda g: (_SEVERITY_ORDER.get(g.draft.severity, 9), -g.draft.confidence),
        )

    @property
    def rejected(self) -> list[GatedFinding]:
        return [g for g in self.gated if not g.passed]


def _hunk_header_for(fdiff: FileDiff, line_start: int, line_end: int) -> str | None:
    for hunk in fdiff.hunks:
        if line_start >= hunk.new_start and line_end <= hunk.new_start + hunk.new_lines - 1:
            return hunk.header
    return None


def clamp_to_hunk(fdiff: FileDiff, line_start: int, line_end: int) -> tuple[int, int] | None:
    """Gate v2: a range that overlaps a hunk but spills outside it (a claim
    about two hunks, or one that starts a few lines above the hunk) is clamped
    to its overlap with the first hunk it touches. None when it touches no
    hunk: that anchor stays rejected."""
    for hunk in fdiff.hunks:
        lo, hi = hunk.new_start, hunk.new_start + max(hunk.new_lines, 1) - 1
        if line_start <= hi and line_end >= lo:
            return max(line_start, lo), min(line_end, hi)
    return None


def _anchor_header(g: GatedFinding, fdiff: FileDiff, *, clamp: bool) -> str | None:
    draft = g.draft
    header = _hunk_header_for(fdiff, draft.line_start, draft.line_end)
    if header is not None or not clamp:
        return header
    clamped = clamp_to_hunk(fdiff, draft.line_start, draft.line_end)
    if clamped is None:
        return None
    g.checks.append(
        CheckRecord(
            "anchor_clamped",
            CheckResult.warn,
            {"from": [draft.line_start, draft.line_end], "to": list(clamped)},
        )
    )
    draft.line_start, draft.line_end = clamped
    return _hunk_header_for(fdiff, draft.line_start, draft.line_end)


def run_gate(
    drafts: list[FindingDraft],
    files: list[FileDiff],
    *,
    min_confidence: float,
    max_inline_comments: int,
    require_evidence: bool = True,
    extra_evidence: dict[str, str] | None = None,
    policy: str = "v1",
) -> GateResult:
    """`extra_evidence`: {path: head code shown to the model outside the hunks}
    (surrounding-code window); quotes from it pass the evidence check. Anchors
    must still sit inside a hunk.

    `policy` "v2" (IDO_GATE_POLICY): clamp a range that spills outside its
    hunk instead of rejecting it, and accept removed top-level lines quoted
    with their diff marker. "v1" is the original behaviour."""
    by_path = {f.new_path: f for f in files}
    extra_evidence = extra_evidence or {}
    v2 = policy == "v2"
    accepted: list[GatedFinding] = []
    result = GateResult(gated=[])

    for draft in drafts:
        g = GatedFinding(draft=draft, external_key=short_id("F"))
        fdiff = by_path.get(draft.file_path)

        # 1. file exists in diff
        if fdiff is None:
            g.checks.append(
                CheckRecord(
                    "file_in_diff",
                    CheckResult.fail,
                    {"file_path": draft.file_path, "known_files": list(by_path)[:20]},
                )
            )
            g.gate_status = "rejected"
            g.rejection_reason = "file not in diff"
        # 2. anchor inside a changed hunk (new side); v2 clamps a spilling range first
        elif (header := _anchor_header(g, fdiff, clamp=v2)) is None:
            g.checks.append(
                CheckRecord(
                    "anchor_in_hunk",
                    CheckResult.fail,
                    {
                        "file_path": draft.file_path,
                        "line_start": draft.line_start,
                        "line_end": draft.line_end,
                        "hunk_ranges": [
                            (h.new_start, h.new_start + h.new_lines - 1) for h in fdiff.hunks
                        ],
                    },
                )
            )
            g.gate_status = "rejected"
            g.rejection_reason = "lines outside changed hunk"
        else:
            g.hunk_header = header
            g.checks.append(CheckRecord("file_in_diff", CheckResult.pass_))
            g.checks.append(CheckRecord("anchor_in_hunk", CheckResult.pass_, {"hunk": header}))
            evidence = check_evidence(
                draft.evidence, fdiff, extra_evidence.get(draft.file_path, ""), any_marker=v2
            )

            # 3. quoted evidence must exist in the changed hunks
            if require_evidence and not evidence.ok:
                g.checks.append(
                    CheckRecord("evidence_in_hunk", CheckResult.fail, evidence.detail())
                )
                g.gate_status = "rejected"
                g.rejection_reason = evidence.reason
            # 4. confidence floor
            elif draft.confidence < min_confidence:
                if require_evidence:
                    g.checks.append(
                        CheckRecord("evidence_in_hunk", CheckResult.pass_, evidence.detail())
                    )
                g.checks.append(
                    CheckRecord(
                        "confidence_threshold",
                        CheckResult.fail,
                        {"confidence": draft.confidence, "min": min_confidence},
                    )
                )
                g.gate_status = "rejected"
                g.rejection_reason = "confidence below threshold"
            else:
                if require_evidence:
                    g.checks.append(
                        CheckRecord("evidence_in_hunk", CheckResult.pass_, evidence.detail())
                    )
                g.checks.append(CheckRecord("confidence_threshold", CheckResult.pass_))

                # 5. default-off nitpicks
                if draft.category == FindingCategory.style and draft.severity in (
                    FindingSeverity.low,
                    FindingSeverity.medium,
                ):
                    g.checks.append(CheckRecord("nitpick_suppression", CheckResult.fail))
                    g.gate_status = "rejected"
                    g.rejection_reason = "nitpick (style/low) suppressed by default"
                else:
                    g.checks.append(CheckRecord("nitpick_suppression", CheckResult.pass_))

                    # 6. duplicate against already-accepted findings
                    dup = next(
                        (
                            a
                            for a in accepted
                            if a.draft.file_path == draft.file_path
                            and _ranges_near(
                                a.draft.line_start,
                                a.draft.line_end,
                                draft.line_start,
                                draft.line_end,
                            )
                            and _claims_similar(
                                a.draft.title + a.draft.description, draft.title + draft.description
                            )
                        ),
                        None,
                    )
                    if dup is not None:
                        g.checks.append(
                            CheckRecord(
                                "duplicate_claim",
                                CheckResult.fail,
                                {"duplicate_of": dup.external_key},
                            )
                        )
                        g.gate_status = "rejected"
                        g.rejection_reason = f"duplicate of {dup.external_key}"
                    else:
                        g.checks.append(CheckRecord("duplicate_claim", CheckResult.pass_))
                        g.gate_status = "passed"
                        accepted.append(g)

        result.gated.append(g)

    # 7. comment budget: passed findings beyond the cap stay stored, unposted
    for i, g in enumerate(result.postable):
        if i >= max_inline_comments:
            g.checks.append(
                CheckRecord("comment_budget", CheckResult.warn, {"max_inline": max_inline_comments})
            )
        else:
            g.checks.append(CheckRecord("comment_budget", CheckResult.pass_))
    for g in result.rejected:
        g.checks.append(CheckRecord("comment_budget", CheckResult.skipped))

    return result

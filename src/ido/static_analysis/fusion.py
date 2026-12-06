"""Static + LLM fusion (spec LLD "Deterministic Reconciliation Formula").

1. Primary-key clustering: findings on the same file_path whose line ranges
   overlap within +/-2 lines form a cluster.
2. Static overrule: if a static tool (Semgrep/CodeQL) and an LLM agent flag
   the same cluster for the same known vulnerability class (same CWE family,
   or the same category with a similar claim), they become ONE comment.
3. Authority attribution: the merged finding keeps the static tool's severity,
   title and exact rule id; the agent's narrative (and fix suggestion, if the
   rule has none) is appended to the explanation. Provenance records every
   source: "found by Semgrep + Security agent".

Static findings are authoritative: they pass G0's deterministic anchor checks
like any finding, but skip the LLM confidence floor, the G2 verifier and the
judge (an LLM must not be able to veto a deterministic security finding).
Provenance lives on GatedFinding.provenance, which only code sets; a model
cannot claim to be a static tool through its JSON output.

Exception: money-guard findings of rules below HIGH confidence
(`StaticFinding.needs_verifier`) are not authoritative. The multi pipeline
adds them to the agents' drafts (`candidate_drafts`) so G0, the G2 verifier
and the judge decide; the single pipeline, which has no verifier, stores them
rejected (`unverified_candidates`) and only shows them to the reviewer as hints.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from ido.core.ids import short_id
from ido.db.models import CheckResult, FindingSeverity
from ido.llm.schema import MAX_DESCRIPTION, MAX_EVIDENCE_ITEMS, MAX_TITLE, FindingDraft
from ido.review.diffmodel import FileDiff
from ido.static_analysis.models import (
    TOOL_LABELS,
    StaticFinding,
    StaticReport,
    severity_rank,
)
from ido.verify.gate import (
    CheckRecord,
    GatedFinding,
    GateResult,
    _claims_similar,
    _hunk_header_for,
)

CLUSTER_SLACK = 2  # spec: overlapping line_range (+/-2 lines)
_CONFIDENCE = {"HIGH": 0.95, "MEDIUM": 0.85, "LOW": 0.7}

# CWE ids that belong to one vulnerability class for merging purposes
_FAMILY = {
    "CWE-23": "CWE-22",
    "CWE-36": "CWE-22",
    "CWE-73": "CWE-22",
    "CWE-99": "CWE-22",
    "CWE-94": "CWE-95",
    "CWE-116": "CWE-79",
    "CWE-80": "CWE-79",
    "CWE-259": "CWE-798",
    "CWE-321": "CWE-798",
    "CWE-77": "CWE-78",
    "CWE-88": "CWE-78",
    "CWE-564": "CWE-89",
}

# How an LLM finding's wording maps to a known class (lower-case substrings)
_CLASS_KEYWORDS: dict[str, tuple[str, ...]] = {
    "CWE-89": ("sql injection", "sqli", "sql query", "raw sql", "parameterized", "parameterised"),
    "CWE-78": ("command injection", "shell injection", "os.system", "shell=true", "os command"),
    "CWE-22": ("path traversal", "directory traversal", "path injection", "../"),
    "CWE-79": ("xss", "cross-site scripting", "cross site scripting", "html injection"),
    "CWE-798": (
        "hardcoded",
        "hard-coded",
        "secret in source",
        "api key in source",
        "committed secret",
        "leaked key",
        "credential in source",
    ),
    "CWE-95": ("eval(", "exec(", "code injection", "arbitrary code"),
    "CWE-502": ("deserializ", "deserialis", "pickle", "yaml.load"),
    "CWE-918": ("ssrf", "server-side request"),
    "CWE-295": ("certificate verification", "verify=false", "tls verification"),
}


def family(cwe: str) -> str:
    return _FAMILY.get(cwe, cwe)


def classes_in_text(text: str) -> set[str]:
    low = text.lower()
    return {cwe for cwe, words in _CLASS_KEYWORDS.items() if any(w in low for w in words)}


def _near(s1: int, e1: int, s2: int, e2: int, slack: int = CLUSTER_SLACK) -> bool:
    return s1 <= e2 + slack and s2 <= e1 + slack


def _sev(value: FindingSeverity | str) -> FindingSeverity:
    return value if isinstance(value, FindingSeverity) else FindingSeverity(value)


def _static_meta(f: StaticFinding) -> dict:
    return {
        "tool": f.tool,
        "tool_version": f.tool_version,
        "rule_id": f.rule_id,
        "cwe": f.cwe,
        "severity": f.severity.value,
        "confidence": f.confidence,
        "lines": [f.line_start, f.line_end],
    }


def provenance_label(prov: dict) -> str:
    """'Semgrep (rule, CWE-89) + CodeQL (py/sql-injection) + Security agent'."""
    parts: list[str] = []
    for meta in prov.get("static", []):
        label = TOOL_LABELS.get(meta["tool"], meta["tool"])
        detail = ", ".join([f"`{meta['rule_id']}`", *meta.get("cwe", [])[:1]])
        parts.append(f"{label} ({detail})")
    parts += prov.get("agents", [])
    return " + ".join(parts)


@dataclass
class FusionResult:
    static: list[GatedFinding] = field(default_factory=list)  # authoritative, in-diff
    merges: list[dict] = field(default_factory=list)  # static<-LLM merges, for audit
    # money-guard candidates (not authoritative): verified, or stored unposted
    candidates: list[GatedFinding] = field(default_factory=list)
    attached: bool = False

    def audit_payload(self) -> dict:
        return {
            "static_findings": [
                {
                    "key": g.external_key,
                    "sources": g.provenance.get("sources", []),
                    "rule_ids": [m["rule_id"] for m in g.provenance.get("static", [])],
                    "file": g.draft.file_path,
                    "line": g.draft.line_start,
                }
                for g in self.static
            ],
            "merged_llm_findings": self.merges,
        }

    def attach(
        self,
        gate: GateResult,
        posted: list[GatedFinding] | None = None,
        *,
        max_inline: int,
        severity_allowed: Callable[[FindingSeverity], bool] | None = None,
    ) -> list[GatedFinding]:
        """Put the static findings into the gate result (stored with the rest)
        and return the full post order: static first (authoritative), then
        `posted` (or the gate's own postable order). The caller cuts it to the
        comment budget; comment_budget checks are recounted on this order."""
        if not self.attached:
            for g in self.static:
                if severity_allowed is not None and not severity_allowed(g.draft.severity):
                    g.gate_status = "rejected"
                    g.rejection_reason = "below repo severity threshold"
                    g.checks.append(CheckRecord("repo_severity_threshold", CheckResult.fail))
            gate.gated[:0] = self.static
            self.attached = True
        rest = [g for g in (posted if posted is not None else gate.postable) if g.passed]
        ordered = sorted(
            [g for g in self.static if g.passed],
            key=lambda g: (severity_rank(_sev(g.draft.severity)), -g.draft.confidence),
        )
        ordered += [g for g in rest if all(g is not s for s in ordered)]
        _recount_budget(gate, ordered, max_inline)
        return ordered


def _recount_budget(gate: GateResult, ordered: list[GatedFinding], max_inline: int) -> None:
    """Re-run the comment_budget check over the final post order."""
    for g in gate.gated:
        g.checks = [c for c in g.checks if c.check_name != "comment_budget"]
    rank = {id(g): i for i, g in enumerate(ordered)}
    for g in gate.gated:
        if not g.passed:
            g.checks.append(CheckRecord("comment_budget", CheckResult.skipped))
        elif rank.get(id(g), max_inline) < max_inline:
            g.checks.append(CheckRecord("comment_budget", CheckResult.pass_))
        else:
            g.checks.append(
                CheckRecord("comment_budget", CheckResult.warn, {"max_inline": max_inline})
            )


def _cluster_static(findings: list[StaticFinding]) -> list[list[StaticFinding]]:
    """Semgrep and CodeQL (or two rules) on the same spot and class -> one cluster."""
    clusters: list[list[StaticFinding]] = []
    for f in sorted(findings, key=lambda x: (x.file_path, x.line_start, x.tool)):
        fam = {family(c) for c in f.cwe}
        for cl in clusters:
            head = cl[0]
            same_spot = head.line_start == f.line_start or (
                # another tool reporting the same issue may anchor a line or
                # two away (sink vs. call); one tool's distinct hits never merge
                head.tool != f.tool
                and _near(head.line_start, head.line_end, f.line_start, f.line_end)
            )
            if (
                head.file_path == f.file_path
                and same_spot
                and fam & {family(c) for c in head.cwe}
                and all(x.tool != f.tool or x.rule_id != f.rule_id for x in cl)
            ):
                cl.append(f)
                break
        else:
            clusters.append([f])
    return clusters


def build_static_findings(report: StaticReport, files: list[FileDiff]) -> list[GatedFinding]:
    """Authoritative static findings -> GatedFindings with G0 anchor checks run."""
    by_path = {f.new_path: f for f in files}
    out: list[GatedFinding] = []
    for cluster in _cluster_static([f for f in report.findings if f.authoritative]):
        # primary = most severe; on a tie prefer the one with dataflow evidence
        primary = sorted(
            cluster, key=lambda f: (severity_rank(f.severity), 0 if f.flow_lines else 1)
        )[0]
        fdiff = by_path.get(primary.file_path)
        if fdiff is None:
            continue
        header = _hunk_header_for(fdiff, primary.line_start, primary.line_end)
        if header is None:
            continue
        evidence: list[str] = []
        for f in cluster:
            evidence += [e for e in f.evidence if e not in evidence]
        cwe: list[str] = []
        for f in cluster:
            cwe += [c for c in f.cwe if c not in cwe]
        description = primary.message
        if cwe:
            description += f"\n\nClass: {', '.join(cwe)}."
        draft = FindingDraft(
            file_path=primary.file_path,
            line_start=primary.line_start,
            line_end=primary.line_end,
            category=primary.category,
            severity=primary.severity,
            title=primary.title[:MAX_TITLE] if len(primary.title) >= 3 else primary.rule_id,
            description=description[:MAX_DESCRIPTION],
            evidence=evidence[:MAX_EVIDENCE_ITEMS],
            confidence=max(_CONFIDENCE.get(f.confidence, 0.85) for f in cluster),
        )
        prov = {
            "sources": [f.tool for f in cluster],
            "static": [_static_meta(f) for f in cluster],
            "agents": [],
            "authoritative": True,
        }
        g = GatedFinding(
            draft=draft,
            external_key=short_id("F"),
            hunk_header=header,
            gate_status="passed",
            provenance=prov,
        )
        g.checks += [
            CheckRecord("file_in_diff", CheckResult.pass_),
            CheckRecord("anchor_in_hunk", CheckResult.pass_, {"hunk": header}),
            CheckRecord(
                "static_authority",
                CheckResult.pass_,
                {"tools": prov["sources"], "rule_ids": [f.rule_id for f in cluster]},
            ),
        ]
        out.append(g)
    return out


GUARD_AGENT = "Money guard"  # label of verifier-routed money-guard candidates


def _candidate_draft(f: StaticFinding) -> FindingDraft:
    description = f.message + (f"\n\nClass: {', '.join(f.cwe)}." if f.cwe else "")
    return FindingDraft(
        file_path=f.file_path,
        line_start=f.line_start,
        line_end=f.line_end,
        category=f.category,
        severity=f.severity,
        title=f.title[:MAX_TITLE] if len(f.title) >= 3 else f.rule_id,
        description=description[:MAX_DESCRIPTION],
        evidence=f.evidence[:MAX_EVIDENCE_ITEMS],
        confidence=_CONFIDENCE.get(f.confidence, 0.85),
    )


def guard_provenance(f: StaticFinding) -> dict:
    """Provenance of a verifier-routed money-guard candidate (not authoritative)."""
    return {"sources": [f.tool], "static": [_static_meta(f)], "agents": [], "authoritative": False}


def candidate_drafts(report: StaticReport) -> list[tuple[FindingDraft, StaticFinding]]:
    """Money-guard candidates as agent drafts (multi: G0 -> G2 verifier -> judge)."""
    return [(_candidate_draft(f), f) for f in report.reportable if f.needs_verifier]


def unverified_candidates(report: StaticReport, files: list[FileDiff]) -> list[GatedFinding]:
    """Single pipeline (no verifier): money-guard candidates stored rejected,
    with a `verifier_required` check, so they are kept for eval but never posted."""
    by_path = {f.new_path: f for f in files}
    out: list[GatedFinding] = []
    for draft, f in candidate_drafts(report):
        fdiff = by_path.get(f.file_path)
        header = _hunk_header_for(fdiff, f.line_start, f.line_end) if fdiff else None
        if header is None:
            continue
        g = GatedFinding(
            draft=draft,
            external_key=short_id("F"),
            hunk_header=header,
            gate_status="rejected",
            rejection_reason=(
                "money guard candidate (lower-confidence rule): needs the verifier, "
                "which did not run (single pipeline or no AI review); shown to the "
                "reviewer as a hint"
            ),
            provenance=guard_provenance(f),
        )
        g.checks.append(CheckRecord("verifier_required", CheckResult.fail, {"rule": f.rule_id}))
        out.append(g)
    return out


def _same_class(static_g: GatedFinding, llm: GatedFinding) -> bool:
    static_fams = {family(c) for m in static_g.provenance["static"] for c in m["cwe"]}
    llm_text = f"{llm.draft.title} {llm.draft.description}"
    if static_fams & {family(c) for c in classes_in_text(llm_text)}:
        return True
    return llm.draft.category == static_g.draft.category and _claims_similar(
        static_g.draft.title + " " + static_g.draft.description, llm_text
    )


def fuse(
    gate: GateResult,
    report: StaticReport,
    files: list[FileDiff],
    *,
    agent_of: Callable[[GatedFinding], str] | None = None,
) -> FusionResult:
    """Build static findings and fold matching LLM findings into them.

    Matching LLM findings (gate-passed only) are marked rejected with a
    `static_fusion` check pointing at the static finding that absorbed them,
    so the stored record shows both and only one comment is posted.
    """
    result = FusionResult(static=build_static_findings(report, files))
    if not result.static:
        return result
    for llm in [g for g in gate.gated if g.passed]:
        target = next(
            (
                s
                for s in result.static
                if s.draft.file_path == llm.draft.file_path
                and _near(
                    s.draft.line_start, s.draft.line_end, llm.draft.line_start, llm.draft.line_end
                )
                and _same_class(s, llm)
            ),
            None,
        )
        if target is None:
            continue
        agent = agent_of(llm) if agent_of else "LLM agent"
        prov = target.provenance
        if agent not in prov["agents"]:
            prov["agents"].append(agent)
        prov["sources"].append(f"agent:{agent}")
        prov.setdefault("merged_llm", []).append(llm.external_key)
        d = target.draft
        narrative = f"{d.description}\n\nAgent analysis ({agent}): {llm.draft.description}"
        evidence = list(d.evidence) + [e for e in llm.draft.evidence if e not in d.evidence]
        target.draft = d.model_copy(
            update={
                "description": narrative[:MAX_DESCRIPTION],
                "suggested_fix": d.suggested_fix or llm.draft.suggested_fix,
                "evidence": evidence[:MAX_EVIDENCE_ITEMS],
                "confidence": max(d.confidence, llm.draft.confidence),
            }
        )
        llm.gate_status = "rejected"
        llm.rejection_reason = (
            f"merged into static finding {target.external_key} (static analysis is "
            "authoritative for this class; agent narrative kept there)"
        )
        llm.checks.append(
            CheckRecord(
                "static_fusion",
                CheckResult.fail,
                {"merged_into": target.external_key, "rule_ids": _rule_ids(target)},
            )
        )
        result.merges.append(
            {"llm_key": llm.external_key, "static_key": target.external_key, "agent": agent}
        )
    return result


def _rule_ids(g: GatedFinding) -> list[str]:
    return [m["rule_id"] for m in g.provenance.get("static", [])]


def context_block(report: StaticReport, *, limit: int = 20) -> str:
    """Static results for the LLM agents' prompt (spec: agents get static
    findings as context). Rule text is ours; paths come from the PR, so the
    caller wraps this block as untrusted data."""
    items = report.reportable[:limit]
    if not items:
        return ""
    lines = [
        "Static analysis (Semgrep/CodeQL) results on the changed lines. Ido posts these "
        "itself as authoritative findings (see 'Static-analysis evidence' in your "
        "instructions for how to use them).",
    ]
    for f in items:
        cwe = f", {', '.join(f.cwe)}" if f.cwe else ""
        lines.append(
            f"- {f.file_path}:{f.line_start} [{f.tool} {f.rule_id}{cwe}; {f.severity.value}] "
            f"{f.title}"
        )
    return "\n".join(lines)

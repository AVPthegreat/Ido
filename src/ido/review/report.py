"""Markdown report renderer — the `review-local` deliverable.

Reads the review + findings + gate_checks rows straight from the DB: the
report is what the pipeline produced, not a parallel code path.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.db.models import Finding, GateCheck, Review
from ido.static_analysis.fusion import provenance_label

_SEV_ORDER = {"critical": 0, "high": 1, "medium": 2, "low": 3}


def render_report(session: Session, review_id: int) -> str:
    review = session.get(Review, review_id)
    if review is None:
        return f"review {review_id} not found"
    findings = list(session.scalars(select(Finding).where(Finding.review_id == review_id)))
    findings.sort(
        key=lambda f: (
            _SEV_ORDER.get(f.severity, 9) if f.gate_status == "passed" else 8,
            -(float(f.confidence or 0)),
        )
    )
    checks_by_finding: dict[int, list[GateCheck]] = {}
    for f in findings:
        checks_by_finding[f.id] = list(
            session.scalars(select(GateCheck).where(GateCheck.finding_id == f.id))
        )

    lines = [
        f"# Ido local review — {review.commit_sha[:10]}",
        "",
        f"- review id: {review.id}, status: {review.status}",
        _models_line(review.models or {}),
        _cost_line(review.models or {}),
        f"- findings stored: {len(findings)} "
        f"(passed: {sum(1 for f in findings if f.gate_status == 'passed')}, "
        f"rejected: {sum(1 for f in findings if f.gate_status == 'rejected')})",
        "",
        review.summary,
        "",
        "## Findings",
        "",
    ]
    if not findings:
        lines.append("_none_")
    for f in findings:
        icon = "✅" if f.gate_status == "passed" else "🚫"
        lines += [
            f"### {icon} {f.external_key} · {f.severity} {f.category} · "
            f"`{f.file_path}:{f.line_start}-{f.line_end}`",
            "",
            f"**{f.title}** (confidence {float(f.confidence or 0):.2f}, "
            f"gate: {f.gate_status}"
            + (f" — {f.gate_reason.get('rejection', '')}" if f.gate_reason else "")
            + ")",
            "",
            f.description,
        ]
        verifier = (f.evidence or {}).get("verifier") or {}
        if verifier.get("verdict"):
            lines += [
                "",
                f"Verifier (G2): **{verifier['verdict']}** — {verifier.get('justification', '')}",
            ]
        prov = (f.evidence or {}).get("provenance") or {}
        if prov.get("static"):
            lines += ["", f"*Found by {provenance_label(prov)}*"]
        quotes = (f.evidence or {}).get("quotes", [])
        if quotes:
            lines += ["", "**Evidence**"] + [f"- `{q}`" for q in quotes]
        if f.suggested_fix:
            lines += ["", f"**Fix**: {f.suggested_fix}"]
        failed = [c for c in checks_by_finding.get(f.id, []) if c.result != "pass"]
        if failed:
            lines += [
                "",
                "Gate checks: " + ", ".join(f"{c.check_name}={c.result}" for c in failed),
            ]
        lines.append("")
    return "\n".join(lines)


def _models_line(models: dict) -> str:
    if models.get("pipeline") == "multi" or "triage" in models:
        routing = models.get("routing") or {}
        roles = ["triage", "security", "logic", "quality", "verifier", "judge"]
        models_used = {routing[r] for r in roles if r in routing}
        if len(models_used) == 1:
            shown = f"all agents={models_used.pop()}"
        else:
            shown = ", ".join(f"{r}={routing[r]}" for r in roles if r in routing)
        ran = ", ".join(models.get("specialists", {}) or []) or "none"
        return f"- pipeline: multi (specialists run: {ran})" + (
            f"; routing: {shown}" if shown else ""
        )
    reviewer = models.get("reviewer", {})
    return (
        f"- pipeline: single · models: {reviewer.get('prompt_version', '?')}"
        f" · {reviewer.get('usage', {}).get('model', '?')}"
    )


def _cost_line(models: dict) -> str:
    budget = models.get("budget")
    degraded = " · DEGRADED to static-only (LLM budget reached)" if models.get("degraded") else ""
    if not budget:
        return "- LLM cost: not metered (offline/fake client: no API calls)" + degraded
    return (
        f"- LLM cost: ${budget.get('cost_usd', 0):.4f} over {budget.get('calls', 0)} call(s),"
        f" {budget.get('tokens', 0)} tokens (cap ${budget['caps']['per_review_usd']:.2f}"
        " per review)" + degraded
    )

"""The static-analysis stage, as the review pipelines call it.

Three small hooks keep the pipelines' own code almost unchanged:

  report = run_static_stage(...)          after the context is built
  fusion = fuse(gate, report, files, ...) after G0 (static_analysis.fusion)
  persist_static(...)                     after findings are stored

`run_static_stage` never raises: any failure is audited as
STATIC_ANALYSIS_FAILED (the spec's error code) and the review continues with
the LLM agents alone.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable

from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import Settings
from ido.db.models import Finding, StaticFindingRecord
from ido.github.client import GitHubClient
from ido.github.fake import FakeGitHubClient
from ido.review.context import ReviewContext, wrap_untrusted
from ido.review.diffmodel import FileDiff
from ido.static_analysis.analyzer import AnalyzerConfig, StaticAnalyzer
from ido.static_analysis.fusion import FusionResult, context_block
from ido.static_analysis.models import StaticReport, ToolRun

log = logging.getLogger(__name__)
ACTOR = "ido-worker"


def run_static_stage(
    session: Session,
    *,
    settings: Settings,
    job_id: uuid.UUID,
    pull_request_id: int,
    github: GitHubClient | FakeGitHubClient,
    repo_full_name: str,
    head_sha: str,
    files: list[FileDiff],
    ctx: ReviewContext | None = None,
) -> StaticReport:
    """Run Semgrep/CodeQL (and the money guard when on) on the PR head's
    changed files. Never raises.

    When `ctx` is given, the reportable results are added to it as an
    untrusted-data block, so the LLM agents see what the tools found.
    """

    def fetch(path: str) -> str:
        return github.get_file_contents(repo_full_name, path, ref=head_sha)

    report = _run_tools(
        session,
        settings=settings,
        job_id=job_id,
        pull_request_id=pull_request_id,
        files=files,
        fetch=fetch,
    )
    if settings.moneyguard_enabled:
        _run_moneyguard(
            session,
            report=report,
            settings=settings,
            job_id=job_id,
            pull_request_id=pull_request_id,
            files=files,
            fetch=fetch,
            ctx=ctx,
            github=github,
            repo_full_name=repo_full_name,
            head_sha=head_sha,
        )
    if ctx is not None:
        block = context_block(report)
        if block:
            ctx.static_context = wrap_untrusted("static_analysis", block)
    return report


def _run_tools(
    session: Session,
    *,
    settings: Settings,
    job_id: uuid.UUID,
    pull_request_id: int,
    files: list[FileDiff],
    fetch: Callable[[str], str],
) -> StaticReport:
    if not settings.static_enabled:
        report = StaticReport(
            runs=[ToolRun(tool="static", status="skipped", error="IDO_STATIC_ENABLED=false")]
        )
        return report
    try:
        analyzer = StaticAnalyzer(AnalyzerConfig.from_settings(settings))
        report = analyzer.analyze(files, fetch)
    except Exception as exc:  # noqa: BLE001 - static failure must not fail the review
        log.exception("static analysis stage crashed")
        report = StaticReport(
            runs=[ToolRun(tool="static", status="failed", error=type(exc).__name__)]
        )
        audit(
            session,
            actor=ACTOR,
            action="static_analysis_failed",
            entity_type="pull_request",
            entity_id=pull_request_id,
            job_id=job_id,
            payload={"code": "STATIC_ANALYSIS_FAILED", "error": type(exc).__name__},
        )
        session.commit()
        return report

    payload = report.to_audit()
    if report.failed:
        payload["code"] = "STATIC_ANALYSIS_FAILED"
    audit(
        session,
        actor=ACTOR,
        action="static_analysis_completed",
        entity_type="pull_request",
        entity_id=pull_request_id,
        job_id=job_id,
        payload=payload,
    )
    session.commit()
    return report


def _run_moneyguard(
    session: Session,
    *,
    report: StaticReport,
    settings: Settings,
    job_id: uuid.UUID,
    pull_request_id: int,
    files: list[FileDiff],
    fetch: Callable[[str], str],
    ctx: ReviewContext | None,
    github: GitHubClient | FakeGitHubClient,
    repo_full_name: str,
    head_sha: str,
) -> None:
    """Money and data-loss guard (ido.moneyguard): adds its findings and the
    per-PR risk to `report`, and marks `ctx` for the focused model pass.
    Never raises: a crash is audited and the review goes on without it."""
    from ido.moneyguard.guard import run_moneyguard

    def list_dir(folder: str) -> list[str]:
        entries = github.list_directory(repo_full_name, folder, ref=head_sha, timeout=2.0)
        return [e["path"] for e in entries if e.get("type") == "file"]

    def fetch_repo(path: str) -> str:
        return github.get_file_contents_fast(repo_full_name, path, ref=head_sha, timeout=2.0)

    try:
        result = run_moneyguard(
            files,
            fetch,
            time_budget_s=settings.moneyguard_time_budget_s,
            max_file_bytes=settings.static_max_file_bytes,
            list_dir=list_dir,
            fetch_repo=fetch_repo,
        )
    except Exception as exc:  # noqa: BLE001 - the guard must not fail the review
        log.exception("money guard crashed")
        report.runs.append(ToolRun(tool="moneyguard", status="failed", error=type(exc).__name__))
        audit(
            session,
            actor=ACTOR,
            action="money_guard_failed",
            entity_type="pull_request",
            entity_id=pull_request_id,
            job_id=job_id,
            payload={"code": "STATIC_ANALYSIS_FAILED", "error": type(exc).__name__},
        )
        session.commit()
        return
    report.runs.append(result.run)
    report.findings.extend(result.findings)
    report.money_risk = result.risk
    if ctx is not None and settings.moneyguard_model_pass and result.relevant:
        ctx.money_focus = True
    audit(
        session,
        actor=ACTOR,
        action="money_guard_completed",
        entity_type="pull_request",
        entity_id=pull_request_id,
        job_id=job_id,
        payload={
            "run": result.run.to_dict(),
            "risk": result.risk.to_dict(),
            "rules": sorted({f.rule_id for f in result.findings if f.reportable}),
            "model_pass": bool(ctx is not None and ctx.money_focus),
        },
    )
    session.commit()


def persist_static(
    session: Session,
    *,
    report: StaticReport,
    fusion: FusionResult | None,
    rows: dict[str, Finding],
    pull_request_id: int,
    job_id: uuid.UUID,
    review_id: int | None,
    commit_sha: str,
    review_models: dict | None = None,
) -> dict:
    """Store every placed static result + stamp provenance on finding rows.

    Returns the updated `review.models` dict (tool versions recorded per
    review; per finding they sit in evidence.provenance.static[].tool_version).
    """
    key_by_fp: dict[str, str] = {}
    if fusion is not None:
        for g in [*fusion.static, *fusion.candidates]:
            row = rows.get(g.external_key)
            if row is not None:
                row.evidence = {**(row.evidence or {}), "provenance": g.provenance}
            for meta in g.provenance.get("static", []):
                fp = f"{meta['tool']}|{meta['rule_id']}|{g.draft.file_path}|{meta['lines'][0]}"
                key_by_fp[fp] = g.external_key
        for merge in fusion.merges:
            row = rows.get(merge["llm_key"])
            if row is not None:
                row.evidence = {
                    **(row.evidence or {}),
                    "merged_into": merge["static_key"],
                }
    for f in report.findings:
        fp = f"{f.tool}|{f.rule_id}|{f.file_path}|{f.line_start}"
        session.add(
            StaticFindingRecord(
                pull_request_id=pull_request_id,
                review_job_id=job_id,
                review_id=review_id,
                commit_sha=commit_sha,
                tool=f.tool,
                tool_version=f.tool_version,
                rule_id=f.rule_id,
                cwe=f.cwe,
                severity=f.severity.value,
                category=f.category.value,
                file_path=f.file_path,
                line_start=f.line_start,
                line_end=f.line_end,
                title=f.title,
                message=f.message,
                evidence={"items": f.evidence, "secret_redacted": f.secret},
                in_diff=f.reportable,
                finding_key=key_by_fp.get(fp),
            )
        )
    models = dict(review_models or {})
    if report.runs:
        models["static"] = {r.tool: r.to_dict() for r in report.runs}
    if report.money_risk is not None:
        models["money_risk"] = report.money_risk.to_dict()
    return models

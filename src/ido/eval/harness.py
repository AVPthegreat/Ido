"""The tiny eval harness (plan Section 13 Level 1, Phase 3 deliverable).

`ido eval run` replays every dataset case through the REAL pipeline
(fake GitHub client, real-or-simulated LLM, real gate, sqlite state), then
scores per-bug recall/localization/precision and writes:

  - a dated markdown + JSON report to eval/results/ (git-tracked trend line)
  - eval_runs + eval_case_results rows into the configured DB

Nondeterminism discipline: `--runs N` replays each case N times and the
aggregate reports MEDIANS, so a single lucky/unlucky sample can't define a
prompt change. Every report carries model id, prompt version, thresholds,
and a config hash — no unattributed numbers.
"""

from __future__ import annotations

import hashlib
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido import __version__
from ido.core.config import get_settings
from ido.db.models import (
    EvalCaseResult,
    EvalRun,
    Finding,
    Installation,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
)
from ido.eval.scoring import aggregate_metrics, score_case
from ido.github.fake import FakeGitHubClient
from ido.llm.client import LLMClient
from ido.llm.prompts import load_prompt
from ido.llm.router import ModelRouter
from ido.repo_config import RepoConfig
from ido.review.pipeline import run_pipeline

HARNESS_VERSION = "1.0.0"


@dataclass
class Case:
    case_id: str
    bug_type: str
    language: str
    pr_title: str
    pr_description: str
    files: list[dict]
    ground_truth: list[dict]


def load_cases(dataset_dir: str | Path) -> list[Case]:
    """Load every *.json case in the dataset dir (or its cases/ subdir), sorted."""
    directory = Path(dataset_dir)
    if (directory / "cases").is_dir():
        directory = directory / "cases"
    if not directory.is_dir():
        raise FileNotFoundError(f"dataset dir not found: {directory}")
    cases: list[Case] = []
    for path in sorted(directory.glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        cases.append(
            Case(
                case_id=raw["case_id"],
                bug_type=raw.get("bug_type", "unknown"),
                language=raw.get("language", "python"),
                pr_title=raw.get("pr_title", raw["case_id"]),
                pr_description=raw.get("pr_description", ""),
                files=raw["files"],
                ground_truth=raw.get("ground_truth", []),
            )
        )
    if not cases:
        raise FileNotFoundError(f"no cases (*.json) in {directory}")
    return cases


def run_case(
    case: Case, llm: LLMClient, factory, uid: int, router: ModelRouter | None = None
) -> tuple[dict, list[dict]]:
    """One pipeline replay. Returns (metrics, findings_snapshot)."""
    start = time.perf_counter()
    session = factory()
    try:
        installation = Installation(
            installation_id=100000 + uid, account_login="eval", account_type="Organization"
        )
        session.add(installation)
        session.flush()
        repository = Repository(
            github_repo_id=200000 + uid,
            installation_id=installation.id,
            full_name=f"eval-run{uid}/{case.case_id}",
        )
        session.add(repository)
        session.flush()
        pr = PullRequest(
            repository_id=repository.id, number=1, head_sha="e" * 40, title=case.pr_title
        )
        session.add(pr)
        session.flush()
        job = ReviewJob(pull_request_id=pr.id, trigger="manual", commit_sha="e" * 40)
        session.add(job)
        session.commit()

        github = FakeGitHubClient(
            pull={
                "number": 1,
                "title": case.pr_title,
                "body": case.pr_description,
                "state": "open",
                "head": {"sha": "e" * 40, "ref": "case"},
                "base": {"sha": "f" * 40, "ref": "main"},
            },
            files=case.files,
        )
        run_pipeline(
            session,
            job=job,
            pull_request=pr,
            repository=repository,
            llm=llm,
            github=github,
            post=False,
            repo_config=RepoConfig(),
            router=router,
        )
        latency_ms = (time.perf_counter() - start) * 1000

        review = session.scalar(select(Review).where(Review.review_job_id == job.id))
        passed = list(
            session.scalars(
                select(Finding).where(
                    Finding.review_id == review.id, Finding.gate_status == "passed"
                )
            )
        )
        findings_snapshot = [
            {
                "external_key": f.external_key,
                "file_path": f.file_path,
                "line_start": f.line_start,
                "line_end": f.line_end,
                "category": f.category,
                "severity": f.severity,
                "title": f.title,
                "confidence": float(f.confidence or 0),
            }
            for f in passed
        ]
        usage = (review.models or {}).get("reviewer", {}).get("usage", {})
        metrics = score_case(
            case.case_id,
            case.ground_truth,
            findings_snapshot,
            posted_comments=0,  # eval never posts
            total_tokens=int(usage.get("total_tokens", 0)),
            latency_ms=latency_ms,
        ).to_metrics()
        return metrics, findings_snapshot
    finally:
        session.close()


def config_hash(model: str, prompt_version: str) -> str:
    settings = get_settings()
    payload = json.dumps(
        {
            "model": model,
            "prompt_version": prompt_version,
            "min_confidence": settings.min_confidence_for(settings.pipeline),
            "max_inline": settings.review_max_inline_comments,
            "max_files": settings.max_files,
            "max_changed_lines": settings.max_changed_lines,
            "harness": HARNESS_VERSION,
        },
        sort_keys=True,
    )
    return hashlib.sha256(payload.encode()).hexdigest()[:8]


def render_report(
    *,
    dataset_name: str,
    cases: list[Case],
    per_case: dict,  # case_id -> metrics of the median run
    aggregate: dict,
    model: str,
    prompt_version: str,
    simulated: bool,
    runs: int,
    started_at: str,
) -> str:
    c_hash = config_hash(model, prompt_version)
    headline = (
        f"recall@±2 `{aggregate.get('recall_localized', 0):.0%}` · "
        f"recall-any `{aggregate.get('recall_any', 0):.0%}` · "
        f"precision `{aggregate.get('precision', 0):.0%}` · "
        f"FP `{aggregate.get('false_positives', 0):.0f}` · "
        f"tokens(case-median) `{aggregate.get('total_tokens', 0):.0f}` · "
        f"latency(case-median) `{aggregate.get('latency_ms', 0):.0f}ms`"
    )
    lines = [
        f"# Eval — {dataset_name} · {started_at}",
        "",
        f"- harness `{HARNESS_VERSION}` · ido `{__version__}` · config `{c_hash}`",
        f"- model `{model}` · reviewer prompt `{prompt_version}` · runs/case `{runs}`",
        f"- cases `{aggregate.get('cases', 0)}` · aggregate (medians): {headline}",
    ]
    if simulated:
        lines.append(
            "- **SIMULATED RUN** (`--llm oracle`): machinery validation only — "
            "NOT a model baseline. Do not compare against real-model reports."
        )
    lines += [
        "",
        "## Per-case",
        "",
        "| case | bug | bugs | caught ±2 | caught any | passed | TP | FP | tokens | ms |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for case in cases:
        m = per_case[case.case_id]
        lines.append(
            f"| {case.case_id} | {case.bug_type} | {m['bugs_total']} "
            f"| {m['bugs_caught_localized']} | {m['bugs_caught_any']} "
            f"| {m['passed_findings']} | {m['true_positives']} "
            f"| {m['false_positives']} | {m['total_tokens']} | {m['latency_ms']} |"
        )
    lines += [
        "",
        "Misses and extra findings per case are in the paired `.json` report",
        "(`per_case[].findings` vs `per_case[].ground_truth`).",
        "",
    ]
    return "\n".join(lines) + "\n"


def run_eval(
    session: Session,
    *,
    dataset_dir: str | Path,
    llm: LLMClient,
    runs: int = 1,
    limit: int | None = None,
    results_dir: str | Path | None = None,
    simulated: bool = False,
    persist: bool = True,
    router: ModelRouter | None = None,
) -> dict:
    """Full harness execution. Returns the report payload dict.

    persist=False skips the eval_runs/eval_case_results writes (report files
    remain the record) — useful before Postgres exists.
    """
    cases = load_cases(dataset_dir)
    if limit:
        cases = cases[:limit]
    dataset_name = Path(dataset_dir).name

    _, prompt_version = load_prompt("reviewer")
    # with a per-agent router (TR-005) the report names every model used
    model = (
        ", ".join(sorted(set(router.table().values())))
        if router is not None
        else getattr(llm, "model", "unknown")
    )

    # one isolated sqlite per invocation so cases can't leak into each other

    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker

    import ido.db.models  # noqa: F401 - register tables
    from ido.db.base import Base

    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)

    all_runs: list[list[dict]] = []
    snapshots: dict[str, list[dict]] = {}
    started_at = datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")
    for uid in range(max(1, runs)):
        run_metrics: list[dict] = []
        for i, case in enumerate(cases):
            metrics, snapshot = run_case(case, llm, factory, uid * 100 + i, router=router)
            run_metrics.append(metrics)
            snapshots[case.case_id] = snapshot
        all_runs.append(run_metrics)

    aggregate = aggregate_metrics(all_runs)
    per_case = {case.case_id: all_runs[0][i] for i, case in enumerate(cases)}

    payload = {
        "harness_version": HARNESS_VERSION,
        "dataset": dataset_name,
        "started_at": started_at,
        "model": model,
        "prompt_version": prompt_version,
        "config_hash": config_hash(model, prompt_version),
        "simulated": simulated,
        "runs_per_case": runs,
        "aggregate": aggregate,
        "per_case": [
            {
                "case_id": c.case_id,
                "bug_type": c.bug_type,
                "ground_truth": c.ground_truth,
                "metrics": per_case[c.case_id],
                "findings": snapshots[c.case_id],
            }
            for c in cases
        ],
    }

    if not persist:
        eval_run_id = None
    else:
        # persist into the caller's DB (the real configured database)
        eval_run = EvalRun(
            harness_version=HARNESS_VERSION,
            dataset_name=dataset_name,
            config_hash=payload["config_hash"],
            model=model,
            simulated=simulated,
            runs_per_case=runs,
            finished_at=None,
            aggregate=aggregate,
        )
        session.add(eval_run)
        session.flush()
        for c in cases:
            session.add(
                EvalCaseResult(
                    eval_run_id=eval_run.id,
                    case_id=c.case_id,
                    metrics=per_case[c.case_id],
                    findings_snapshot=snapshots[c.case_id],
                    expected_snapshot=c.ground_truth,
                )
            )
        session.commit()
        eval_run_id = eval_run.id

    # write git-tracked reports
    report_md = render_report(
        dataset_name=dataset_name,
        cases=cases,
        per_case=per_case,
        aggregate=aggregate,
        model=model,
        prompt_version=prompt_version,
        simulated=simulated,
        runs=runs,
        started_at=started_at,
    )
    out_dir = Path(results_dir) if results_dir else Path("eval/results")
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    tag = "simulated" if simulated else "run"
    md_path = out_dir / f"{stamp}-{dataset_name}-{tag}.md"
    json_path = out_dir / f"{stamp}-{dataset_name}-{tag}.json"
    md_path.write_text(report_md, encoding="utf-8")
    json_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")

    return {
        "report": report_md,
        "markdown_path": str(md_path),
        "json_path": str(json_path),
        "aggregate": aggregate,
        "eval_run_id": eval_run_id,
        **payload,
    }

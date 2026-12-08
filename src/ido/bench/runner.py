"""The benchmark runner (spec BR-010, "Evaluation", "ML/GenAI Evaluation").

    ido eval run --config static,single,multi,pragent --llm real --split heldout

Replays every labelled case through the REAL pipeline code (fake GitHub
transport, sqlite state) once per configuration and scores posted comments
against the ground truth:

  static     the deterministic static layer alone, no LLM: the real pipeline in
             static-analysis-only mode (Semgrep with Ido's rules, plus CodeQL
             when IDO_CODEQL_ENABLED=true). The spec's "static-analysis-only
             baseline". A case where Semgrep is unavailable is an error, never
             a silent zero.
  signals    the old built-in regex signals (verify/static.py) alone, kept as a
             floor for comparison
  single     one reviewer agent (IDO_PIPELINE=single)
  multi      triage -> specialists -> G0 -> verifier -> judge (IDO_PIPELINE=multi)
  multi-mcp  multi, with agent context gathered through Ido's MCP server
  pragent    PR-Agent 0.49 `/review` as the external baseline (ido.bench.pragent)
  first-file, smallest-file
             trivial location baselines, no model (ido.bench.baselines): what a
             score must beat (file order / change size can point at the bug)

Honesty rules baked in:
  - `--llm fake` runs are plumbing checks. Reports say so on every page and
    they never update `latest.json` (the file the dashboard reads).
  - `latest.json` is only updated by measurements: an LLM-free config, or an
    LLM config with `--llm real`.
  - The ground truth never reaches any provider; the fake sees only prompts.
  - `--llm real` uses the worker's per-agent routing (`build_router()`, one
    model per agent) and stops once the run's recorded spend passes
    `max_usd` (CLI `--max-usd`, default $10), counting every repeat.

Repeats (`--repeats N`): LLM configurations (and PR-Agent) review every case
N times. The detailed summary (per case, per language, ...) is run 1's; the
config also gets `repeat_runs` (each run's overall and per-split numbers) and
`repeat_stats` (mean and 95% CI across runs, `ido.bench.metrics.mean_ci`).
LLM-free configurations are deterministic and run once.
"""

from __future__ import annotations

import contextlib
import json
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from ido import __version__
from ido.bench.baselines import BASELINES, file_level, posted_for
from ido.bench.metrics import (
    CaseResult,
    aggregate,
    breakdown_by,
    breakdown_by_agent,
    breakdown_by_area,
    cost_by_stage,
    repeat_summary,
    score_case,
)
from ido.bench.pricing import cost_usd
from ido.bench.providers import RecordingLLM

BENCH_VERSION = "2.0.0"
HEAD_SHA = "e" * 40
BASE_SHA = "f" * 40
LLM_CONFIGS = {"single", "multi", "multi-mcp"}
ALL_CONFIGS = [
    "static",
    "signals",
    "single",
    "multi",
    "multi-mcp",
    "pragent",
    "first-file",
    "smallest-file",
]
DEFAULT_MAX_USD = 10.0


class SpendCeilingReached(RuntimeError):
    """The benchmark's own spend ceiling (separate from the worker's caps)."""


@dataclass
class BenchCase:
    case_id: str
    group: str
    split: str
    language: str
    pr_title: str
    pr_description: str
    files: list[dict]
    ground_truth: list[dict]
    base_files: dict[str, str]
    head_files: dict[str, str]


def load_bench(dataset_dir: str | Path, split: str = "all") -> list[BenchCase]:
    directory = Path(dataset_dir)
    cases_dir = directory / "cases" if (directory / "cases").is_dir() else directory
    cases = []
    for path in sorted(cases_dir.glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw.get("exclude"):  # a person judged the case unusable (real_v3 label kit)
            continue
        case = BenchCase(
            case_id=raw["case_id"],
            group=raw.get("group", "unknown"),
            split=raw.get("split", "heldout"),
            language=raw.get("language", "python"),
            pr_title=raw.get("pr_title", raw["case_id"]),
            pr_description=raw.get("pr_description", ""),
            files=raw["files"],
            ground_truth=raw.get("ground_truth", []),
            base_files=raw.get("base_files", {}),
            head_files=raw.get("head_files", {}),
        )
        if split in ("all", case.split):
            cases.append(case)
    if not cases:
        raise FileNotFoundError(f"no cases for split={split!r} in {cases_dir}")
    return cases


@contextlib.contextmanager
def settings_env(**values: str) -> Iterator[None]:
    """Temporarily set IDO_* env vars and refresh the cached settings."""
    from ido.core.config import get_settings

    old = {k: os.environ.get(k) for k in values}
    os.environ.update(values)
    get_settings.cache_clear()
    try:
        yield
    finally:
        for k, v in old.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        get_settings.cache_clear()


def fake_github(case: BenchCase) -> Any:
    from ido.github.fake import FakeGitHubClient

    contents = {f"{p}@{HEAD_SHA}": t for p, t in case.head_files.items()}
    contents.update({f"{p}@{BASE_SHA}": t for p, t in case.base_files.items()})
    return FakeGitHubClient(
        pull={
            "number": 1,
            "title": case.pr_title,
            "body": case.pr_description,
            "state": "open",
            "head": {"sha": HEAD_SHA, "ref": "case"},
            "base": {"sha": BASE_SHA, "ref": "main"},
        },
        files=case.files,
        file_contents=contents,
    )


def _ensure_tables(engine: Any) -> None:
    import ido.db.models  # noqa: F401 - register tables
    from ido.db.base import Base

    Base.metadata.create_all(engine)


def run_signals_case(case: BenchCase) -> CaseResult:
    from ido.mcp.tools import static_signal_findings
    from ido.review.diffmodel import parse_files

    start = time.perf_counter()
    hits = static_signal_findings(parse_files(case.files))
    posted = [
        {
            "file_path": h["file_path"],
            "line_start": h["line"],
            "line_end": h["line"],
            "category": "static",
            "agent": f"static:{h['rule']}",
            "evidence": [],
        }
        for h in hits
    ]
    return CaseResult(
        case_id=case.case_id,
        split=case.split,
        group=case.group,
        bugs=case.ground_truth,
        posted=posted,
        latency_ms=round((time.perf_counter() - start) * 1000, 1),
        cost_usd=0.0,
    )


def _attribute(finding: Any, records: list) -> str:
    for rec in records:
        for d in rec.drafts:
            if (
                d["file_path"] == finding.file_path
                and d["line_start"] == finding.line_start
                and d["title"] == finding.title
            ):
                return rec.stage
    return "unknown"


def _ceiling_cost(r: CaseResult) -> float:
    """Spend counted against --max-usd. A model without a known price is
    charged the worker's conservative fallback rate, never $0, so an unknown
    price can not bypass the ceiling."""
    if r.cost_usd is not None:
        return r.cost_usd
    from ido.core.config import get_settings

    s = get_settings()
    return (
        r.prompt_tokens * s.llm_unknown_input_usd_per_mtok
        + r.completion_tokens * s.llm_unknown_output_usd_per_mtok
    ) / 1_000_000


def _static_agent(finding: Any) -> str:
    """'static:<tool>' for a finding the static layer produced (fused or not)."""
    prov = (finding.evidence or {}).get("provenance") or {}
    tools = [s.get("tool") for s in prov.get("static") or [] if s.get("tool")]
    return f"static:{'+'.join(sorted(set(tools)))}" if tools else ""


def run_pipeline_case(
    case: BenchCase,
    llm: RecordingLLM,
    uid: int,
    config: str,
    router: Any = None,
    *,
    github: Any = None,
    post: bool = False,
) -> CaseResult:
    """Review one case through the real pipeline. `github` (default: a fresh
    FakeGitHubClient for the case) and `post` let a caller capture the exact
    review Ido would post (ido.bench.martian reads `github.calls`)."""
    from ido.core.config import get_settings
    from ido.db.models import (
        AuditEvent,
        Finding,
        Installation,
        PullRequest,
        Repository,
        Review,
        ReviewJob,
    )
    from ido.repo_config import RepoConfig
    from ido.review.pipeline import run_pipeline

    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    _ensure_tables(engine)
    session = sessionmaker(bind=engine, expire_on_commit=False)()
    llm.reset()
    error = ""
    posted: list[dict] = []
    dropped: list[dict] = []
    start = time.perf_counter()
    try:
        inst = Installation(installation_id=uid, account_login="bench", account_type="User")
        session.add(inst)
        session.flush()
        repo = Repository(
            github_repo_id=uid, installation_id=inst.id, full_name=f"bench/{case.case_id}"
        )
        session.add(repo)
        session.flush()
        pr = PullRequest(repository_id=repo.id, number=1, head_sha=HEAD_SHA, title=case.pr_title)
        session.add(pr)
        session.flush()
        job = ReviewJob(pull_request_id=pr.id, trigger="manual", commit_sha=HEAD_SHA)
        session.add(job)
        session.commit()
        run_pipeline(
            session,
            job=job,
            pull_request=pr,
            repository=repo,
            llm=llm,
            github=github if github is not None else fake_github(case),
            post=post,
            # a bench case has no .ido.yml: IDO_PROOF_ENABLED alone opts the
            # run in to proof-carrying findings (proven precision, metrics.py)
            repo_config=RepoConfig(proof=get_settings().proof_enabled),
            router=router,
        )
        review = session.scalar(select(Review).where(Review.review_job_id == job.id))
        if review is None:
            raise RuntimeError("pipeline stored no review")
        rows = list(
            session.scalars(
                select(Finding).where(
                    Finding.review_id == review.id, Finding.gate_status == "passed"
                )
            )
        )
        # posted = what the pipeline decided to post, after the judge (multi),
        # static/LLM fusion, learnings, severity threshold and the comment
        # budget: the `review_planned` audit event both pipelines write
        planned = session.scalar(
            select(AuditEvent).where(
                AuditEvent.job_id == job.id, AuditEvent.action == "review_planned"
            )
        )
        keys = set((planned.payload or {}).get("post", [])) if planned else set()
        # every stored finding that was NOT posted, with why (gate, verifier,
        # judge, budget): the diagnosis data for recall work (a dropped
        # finding on the bug's lines is a filter problem, not a finding one)
        all_rows = list(session.scalars(select(Finding).where(Finding.review_id == review.id)))
        records_now = list(llm.records)
        for r in all_rows:
            if r.external_key in keys:
                continue
            reason = (r.gate_reason or {}).get("rejection") or (
                "not planned (judge or comment budget)" if r.gate_status == "passed" else ""
            )
            dropped.append(
                {
                    "file_path": r.file_path,
                    "line_start": r.line_start,
                    "line_end": r.line_end,
                    "category": r.category,
                    "title": r.title,
                    "confidence": float(r.confidence) if r.confidence is not None else None,
                    "agent": _attribute(r, records_now),
                    "reason": str(reason)[:240],
                    "evidence": list((r.evidence or {}).get("quotes") or [])[:6],
                }
            )
        rows = [r for r in rows if r.external_key in keys]
        if config == "static":
            ran = session.scalar(
                select(AuditEvent).where(
                    AuditEvent.job_id == job.id,
                    AuditEvent.action == "static_analysis_completed",
                )
            )
            runs = (ran.payload or {}).get("runs", []) if ran else []
            if not any(r.get("tool") == "semgrep" and r.get("status") == "ok" for r in runs):
                raise RuntimeError(f"semgrep did not run: {runs}")
        records = list(llm.records)
        for r in rows:
            posted.append(
                {
                    "file_path": r.file_path,
                    "line_start": r.line_start,
                    "line_end": r.line_end,
                    "category": r.category,
                    "severity": r.severity,
                    "title": r.title,
                    "agent": _static_agent(r) or _attribute(r, records),
                    "evidence": list((r.evidence or {}).get("quotes") or []),
                    # proof-carrying findings: proven | not_proven | error | skipped | None
                    "proof": r.proof_status,
                }
            )
    except Exception as exc:  # noqa: BLE001 - a crashed case is a scored failure, not a crash
        error = f"{type(exc).__name__}: {exc}"[:300]
    finally:
        session.close()
        engine.dispose()
    latency = round((time.perf_counter() - start) * 1000, 1)
    records = llm.reset()
    prompt = sum(r.prompt_tokens for r in records)
    completion = sum(r.completion_tokens for r in records)
    costs = [cost_usd(r.model, r.prompt_tokens, r.completion_tokens) for r in records]
    stages: dict[str, dict] = {}
    for rec, c in zip(records, costs, strict=True):
        row = stages.setdefault(
            rec.stage, {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0}
        )
        row["calls"] += 1
        row["prompt_tokens"] += rec.prompt_tokens
        row["completion_tokens"] += rec.completion_tokens
        row["cost_usd"] += c or 0.0
    return CaseResult(
        case_id=case.case_id,
        split=case.split,
        group=case.group,
        bugs=case.ground_truth,
        posted=posted,
        latency_ms=latency,
        cost_usd=None if any(c is None for c in costs) else round(sum(c or 0 for c in costs), 6),
        prompt_tokens=prompt,
        completion_tokens=completion,
        error=error,
        stages=stages,
        dropped=dropped,
        drafts=[{"stage": rec.stage, **d} for rec in records for d in rec.drafts],
    )


def _summarise(results: list[CaseResult], cases: list[BenchCase]) -> dict:
    files_of = {c.case_id: c.files for c in cases}
    for r in results:
        score_case(r, files_of[r.case_id])
    splits = sorted({r.split for r in results})
    return {
        "overall": aggregate(results),
        "splits": {s: aggregate([r for r in results if r.split == s]) for s in splits},
        "by_area": breakdown_by_area(results),
        "by_agent": breakdown_by_agent(results),
        "cost_by_stage": cost_by_stage(results),
        "by_language": breakdown_by(results, {c.case_id: c.language for c in cases}),
        "by_project": breakdown_by(
            results, {c.case_id: c.case_id.rsplit("_", 1)[0] for c in cases}
        ),
        "cases": [
            {
                "case_id": r.case_id,
                "split": r.split,
                "group": r.group,
                "bugs": len(r.bugs),
                "tp": r.tp,
                "fp": r.fp,
                "fn": r.fn,
                "latency_ms": r.latency_ms,
                "cost_usd": r.cost_usd,
                "tokens": r.prompt_tokens + r.completion_tokens,
                "error": r.error,
                "posted": r.posted,
                "dropped": r.dropped,
                "drafts": r.drafts,
                "missed": [b for i, b in enumerate(r.bugs) if i not in {bi for bi, _ in r.matches}],
            }
            for r in results
        ],
    }


def run_bench(
    *,
    dataset_dir: str | Path,
    configs: list[str],
    llm_mode: str,
    split: str = "all",
    limit: int | None = None,
    results_dir: str | Path = "eval/results/bench",
    llm_factory: Any = None,
    pragent_python: str | None = None,
    max_usd: float = DEFAULT_MAX_USD,
    repeats: int = 1,
) -> dict:
    """Run the configurations and write JSON + Markdown + SVG charts."""
    from ido.bench import report

    unknown = [c for c in configs if c not in ALL_CONFIGS]
    if unknown:
        raise ValueError(f"unknown configs {unknown}; choose from {ALL_CONFIGS}")
    cases = load_bench(dataset_dir, split)
    if limit:
        cases = cases[:limit]

    from ido.bench.providers import recording_router
    from ido.llm.router import ModelRouter

    inner = None
    routed = None  # per-agent ModelRouter for --llm real (TR-005)
    if any(c in LLM_CONFIGS for c in configs):
        if llm_factory is not None:
            inner = llm_factory()
        elif llm_mode == "fake":
            from ido.bench.providers import BenchFakeLLM

            inner = BenchFakeLLM()
        else:
            from ido.bench.providers import make_real_router

            routed = make_real_router()
    routing: dict[str, str] | None = routed.table() if routed is not None else None
    if routing is not None:
        model: str | None = ", ".join(sorted(set(routing.values())))
    else:
        model = getattr(inner, "model", None)

    started = datetime.now(UTC)
    out_configs: dict[str, dict] = {}
    if repeats < 1:
        raise ValueError("repeats must be at least 1")
    spent_before: list[CaseResult] = []  # every finished LLM case, all configs and repeats

    def run_llm_config(config: str, run_no: int) -> list[CaseResult]:
        if routed is not None:
            llm, router = recording_router(routed)
        else:
            assert inner is not None
            llm = RecordingLLM(inner)
            router = ModelRouter.single(llm)
        env = {
            "IDO_PIPELINE": "single" if config == "single" else "multi",
            "IDO_CONTEXT_VIA_MCP": "true" if config == "multi-mcp" else "false",
            "IDO_MCP_TRANSPORT": "inprocess",
        }
        results: list[CaseResult] = []
        with settings_env(**env):
            for i, c in enumerate(cases):
                if llm_mode != "fake":
                    spent = sum(_ceiling_cost(r) for r in spent_before + results)
                    if spent > max_usd:
                        raise SpendCeilingReached(
                            f"benchmark stopped before case {c.case_id} of {config} "
                            f"(run {run_no}): recorded spend ${spent:.2f} passed "
                            f"--max-usd ${max_usd:.2f}"
                        )
                results.append(run_pipeline_case(c, llm, 900000 + i, config, router=router))
        return results

    for config in configs:
        runs: list[list[CaseResult]] = []
        provider = "none"
        if config in BASELINES:
            runs = [
                [
                    CaseResult(
                        case_id=c.case_id,
                        split=c.split,
                        group=c.group,
                        bugs=c.ground_truth,
                        posted=posted_for(c.files, config),
                        latency_ms=0.0,
                        cost_usd=0.0,
                    )
                    for c in cases
                ]
            ]
        elif config == "signals":
            runs = [[run_signals_case(c) for c in cases]]
        elif config == "static":
            from ido.llm.client import NoLLM

            llm = RecordingLLM(NoLLM())
            with settings_env(IDO_STATIC_ONLY="true", IDO_PIPELINE="single"):
                runs = [
                    [run_pipeline_case(c, llm, 800000 + i, config) for i, c in enumerate(cases)]
                ]
        elif config == "pragent":
            from ido.bench.pragent import run_pragent_cases

            provider = "fake" if llm_mode == "fake" else "real"
            for _ in range(repeats):
                runs.append(
                    run_pragent_cases(cases, python=pragent_python, fake=llm_mode == "fake")
                )
                spent_before.extend(runs[-1])
        else:
            provider = "fake" if llm_mode == "fake" else "real"
            for run_no in range(1, repeats + 1):
                runs.append(run_llm_config(config, run_no))
                spent_before.extend(runs[-1])
        summary = _summarise(runs[0], cases)
        if len(runs) > 1:
            per_run = [summary] + [_summarise(r, cases) for r in runs[1:]]
            summary["repeat_runs"] = [
                {"run": n, "overall": p["overall"], "splits": p["splits"]}
                for n, p in enumerate(per_run, start=1)
            ]
            summary["repeat_stats"] = {
                "runs": len(per_run),
                "overall": repeat_summary([p["overall"] for p in per_run]),
                "splits": {
                    split: repeat_summary([p["splits"][split] for p in per_run])
                    for split in summary["splits"]
                },
            }
        if config in BASELINES:
            summary["file_level"] = file_level(cases, config)
        summary["repeats"] = len(runs)
        summary["provider"] = provider
        summary["model"] = (
            model if config in LLM_CONFIGS else ("pr-agent" if config == "pragent" else None)
        )
        summary["measurement"] = provider in ("none", "real")
        if routing is not None and config in LLM_CONFIGS:
            summary["routing"] = routing
        out_configs[config] = summary

    payload = {
        "bench_version": BENCH_VERSION,
        "ido_version": __version__,
        "dataset": Path(dataset_dir).name,
        "split": split,
        "cases": len(cases),
        "repeats": repeats,
        "llm": llm_mode,
        "model": model,
        "routing": routing,
        "started_at": started.strftime("%Y-%m-%d %H:%M UTC"),
        "finished_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "configs": out_configs,
    }
    paths = report.write_reports(payload, Path(results_dir))
    return {**payload, "paths": paths}

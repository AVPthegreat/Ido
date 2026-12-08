"""Orchestrates a Martian run: fetch -> estimate -> review -> their judge -> report.

Dry run (`dry_run=True`): BenchFakeLLM reviews, FakeJudgeBackend judges, 3 PRs
by default. Free, offline after the fetch, and labelled FAKE everywhere: it
proves the harness and Martian's scripts work end to end, nothing more.

Real run: needs IDO_MARTIAN_BENCH_ENABLED=true (off by default), IDO_LLM_* for
Ido's reviewers and a judge key in the env var named by `judge_api_key_env`.
It prints the cost estimate and stops unless `yes=True`; it refuses when the
high estimate passes `max_usd`; while running, ONE budget (`max_usd`) covers
both sides:

  - review: before each PR, spent + the per-PR high estimate + the judge's
    high estimate must fit in max_usd, else the run stops before that PR;
  - judge: the gateway's hard cap is max_usd minus what the review spent.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ido import __version__
from ido.bench.martian import dataset, judge
from ido.bench.martian.estimate import CostEstimate, build_estimate
from ido.bench.martian.gateway import (
    Backend,
    FakeJudgeBackend,
    ForwardBackend,
    Gateway,
    SpendMeter,
)
from ido.bench.runner import (
    BenchCase,
    SpendCeilingReached,
    _ceiling_cost,
    fake_github,
    load_bench,
    run_pipeline_case,
    settings_env,
)

DEFAULT_JUDGE_MODEL = "anthropic/claude-opus-4-5-20251101"  # the dashboard's default judge
DEFAULT_JUDGE_BASE_URL = "https://api.withmartian.com/v1"  # Martian's own default
DEFAULT_JUDGE_KEY_ENV = "IDO_MARTIAN_JUDGE_API_KEY"
DEFAULT_JUDGE_PRICE = (5.0, 25.0)  # USD per MTok in/out, Claude Opus 4.5 list price
DRY_RUN_PRS = 3
DEFAULT_RESULTS_DIR = Path("eval/results/martian")
# Published Martian numbers quoted in the demo plan. These come from Martian's
# ONLINE leaderboard (Oct 2026); the offline table in each report is the
# like-for-like comparison (same 50 PRs, same judge, same scoring code).
PUBLISHED_ONLINE_F1 = {"cubic": 64.9, "copilot": 60.9, "greptile": 60.8, "coderabbit": 51.2}


class MartianNotEnabled(RuntimeError):
    pass


@dataclass
class ReviewedPR:
    pr: dataset.MartianPR
    comments: list[dict]  # what Ido would post: {path, line, body}
    cost_usd: float
    error: str
    findings: int


def posted_comments(github: Any) -> list[dict]:
    """The review Ido posted to the fake GitHub, as Martian's step 1 records it:
    the review body (path None) plus each inline comment."""
    out: list[dict] = []
    for call in getattr(github, "calls", []):
        if call.get("op") != "post_review":
            continue
        if call.get("body"):
            out.append({"path": None, "line": None, "body": call["body"]})
        for c in call.get("comments") or []:
            out.append({"path": c.get("path"), "line": c.get("line"), "body": c.get("body", "")})
    return out


def _load_cases(data_dir: Path, prs: list[dataset.MartianPR]) -> dict[str, BenchCase]:
    cases = {c.case_id: c for c in load_bench(dataset.cases_dir(data_dir))}
    missing = [p.case_id for p in prs if p.case_id not in cases]
    if missing:
        raise FileNotFoundError(f"cases not fetched: {missing}; run `ido martian fetch`")
    return cases


def _fake_router() -> tuple[Any, Any]:
    from ido.bench.providers import BenchFakeLLM, RecordingLLM
    from ido.llm.router import ModelRouter

    llm = RecordingLLM(BenchFakeLLM())
    return llm, ModelRouter.single(llm)


def review_prs(
    prs: list[dataset.MartianPR],
    cases: dict[str, BenchCase],
    *,
    llm: Any,
    router: Any,
    budget_usd: float | None = None,
    per_case_reserve_usd: float = 0.0,
    pipeline: str = "multi",
    fake: bool = False,
) -> list[ReviewedPR]:
    """Review each PR through the real pipeline and capture the posted review.
    With `budget_usd`, stops BEFORE a PR whose high estimate would not fit."""
    from ido.bench.runner import CaseResult

    out: list[ReviewedPR] = []
    spent: list[CaseResult] = []
    env = {
        "IDO_PIPELINE": pipeline,
        "IDO_CONTEXT_VIA_MCP": "false",
        "IDO_MCP_TRANSPORT": "inprocess",
    }
    with settings_env(**env):
        for i, pr in enumerate(prs):
            if budget_usd is not None:
                so_far = sum(_ceiling_cost(r) for r in spent)
                if so_far + per_case_reserve_usd > budget_usd:
                    raise SpendCeilingReached(
                        f"stopped before {pr.case_id}: spent ${so_far:.2f} + next PR's high "
                        f"estimate ${per_case_reserve_usd:.2f} would pass the review budget "
                        f"${budget_usd:.2f}"
                    )
            case = cases[pr.case_id]
            gh = fake_github(case)
            result = run_pipeline_case(
                case, llm, 700000 + i, pipeline, router=router, github=gh, post=True
            )
            spent.append(result)
            out.append(
                ReviewedPR(
                    pr=pr,
                    comments=posted_comments(gh),
                    cost_usd=0.0 if fake else _ceiling_cost(result),
                    error=result.error,
                    findings=len(result.posted),
                )
            )
    return out


def estimate_cost(
    prs: list[dataset.MartianPR],
    cases: dict[str, BenchCase],
    *,
    judge_price: tuple[float, float] = DEFAULT_JUDGE_PRICE,
    pipeline: str = "multi",
) -> CostEstimate:
    """Fake-review every PR (free) to measure prompt sizes, then price them."""
    llm, router = _fake_router()
    stages: dict[str, dict] = {}
    with settings_env(IDO_PIPELINE=pipeline, IDO_CONTEXT_VIA_MCP="false"):
        for i, pr in enumerate(prs):
            r = run_pipeline_case(cases[pr.case_id], llm, 600000 + i, pipeline, router=router)
            for stage, row in r.stages.items():
                agg = stages.setdefault(stage, {"calls": 0, "prompt_tokens": 0})
                agg["calls"] += row["calls"]
                agg["prompt_tokens"] += row["prompt_tokens"]
    return build_estimate(
        stages,
        [len(p.comments) for p in prs],
        judge_input_usd_per_mtok=judge_price[0],
        judge_output_usd_per_mtok=judge_price[1],
    )


def prepare(
    data_dir: Path,
    *,
    limit: int | None,
    only: list[str] | None,
    run: dataset.CommandRunner = dataset.run_command,
    progress: Any = print,
) -> tuple[Path, list[dataset.MartianPR], dict[str, BenchCase]]:
    offline = dataset.fetch_benchmark(data_dir, run=run)
    prs = dataset.select_prs(dataset.load_prs(offline), limit=limit, only=only)
    for n, pr in enumerate(prs, 1):
        progress(f"[fetch {n}/{len(prs)}] {pr.url}")
        dataset.fetch_case(pr, data_dir, run=run)
    return offline, prs, _load_cases(data_dir, prs)


def _metrics_row(m: dict | None) -> dict | None:
    if not m:
        return None
    shares = {"precision", "recall", "f1", "fbeta"}
    return {k: (round(float(v) * 100, 1) if k in shares else v) for k, v in m.items()}


def run_martian(
    *,
    data_dir: Path = dataset.DEFAULT_DATA_DIR,
    dry_run: bool,
    limit: int | None = None,
    only: list[str] | None = None,
    max_usd: float = 10.0,
    yes: bool = False,
    judge_model: str | None = None,
    judge_base_url: str = DEFAULT_JUDGE_BASE_URL,
    judge_upstream_model: str | None = None,
    judge_api_key_env: str = DEFAULT_JUDGE_KEY_ENV,
    judge_price: tuple[float, float] = DEFAULT_JUDGE_PRICE,
    results_dir: Path = DEFAULT_RESULTS_DIR,
    pipeline: str = "multi",
    judge_python: Path | None = None,
    uv: str | None = None,
    run: dataset.CommandRunner = dataset.run_command,
    progress: Any = print,
    judge_backend: Backend | None = None,  # tests
    llm_router: tuple[Any, Any] | None = None,  # tests: (RecordingLLM, ModelRouter)
) -> dict:
    from ido.core.config import get_settings

    if not dry_run and not get_settings().martian_bench_enabled:
        raise MartianNotEnabled(
            "real Martian runs are off by default: set IDO_MARTIAN_BENCH_ENABLED=true"
        )
    if dry_run:
        limit = limit if limit is not None else (None if only else DRY_RUN_PRS)
        judge_model = judge_model or FakeJudgeBackend.model
    judge_model = judge_model or DEFAULT_JUDGE_MODEL

    offline, prs, cases = prepare(data_dir, limit=limit, only=only, run=run, progress=progress)
    estimate = estimate_cost(prs, cases, judge_price=judge_price, pipeline=pipeline)
    progress(estimate.render(None if dry_run else max_usd))

    started = datetime.now(UTC)
    if dry_run:
        meter = SpendMeter(cap_usd=0.0, input_usd_per_mtok=0.0, output_usd_per_mtok=0.0)
        backend: Backend = judge_backend or FakeJudgeBackend(meter)
        if isinstance(backend, FakeJudgeBackend):
            meter = backend.meter
        llm, router = llm_router or _fake_router()
        reviewed = review_prs(prs, cases, llm=llm, router=router, pipeline=pipeline, fake=True)
    else:
        if estimate.total_high_usd > max_usd:
            raise SpendCeilingReached(
                f"high estimate ${estimate.total_high_usd:.2f} passes --max-usd "
                f"${max_usd:.2f}; raise the cap or select fewer PRs (--limit)"
            )
        if not yes:
            return {"estimate": estimate.to_dict(), "started": False}
        api_key = os.environ.get(judge_api_key_env, "")
        if not api_key and judge_backend is None:
            raise MartianNotEnabled(f"judge key missing: set {judge_api_key_env}")
        if llm_router is None:
            from ido.bench.providers import make_real_router, recording_router

            llm, router = recording_router(make_real_router())
        else:
            llm, router = llm_router
        review_budget = max_usd - estimate.judge_high_usd
        reviewed = review_prs(
            prs,
            cases,
            llm=llm,
            router=router,
            budget_usd=review_budget,
            per_case_reserve_usd=estimate.per_case_high_usd,
            pipeline=pipeline,
        )
        review_spent = sum(r.cost_usd for r in reviewed)
        meter = SpendMeter(
            cap_usd=max(0.0, max_usd - review_spent),
            input_usd_per_mtok=judge_price[0],
            output_usd_per_mtok=judge_price[1],
        )
        backend = judge_backend or ForwardBackend(
            meter, base_url=judge_base_url, api_key=api_key, upstream_model=judge_upstream_model
        )
        if isinstance(backend, ForwardBackend):
            meter = backend.meter

    stamp = started.strftime("%Y%m%d-%H%M%S")
    run_dir = Path(results_dir) / f"{stamp}-{'dry' if dry_run else 'real'}"
    run_dir.mkdir(parents=True, exist_ok=True)
    workspace = judge.build_workspace(
        offline,
        data_dir / "runs" / stamp / "workspace",
        reviews={r.pr.url: r.comments for r in reviewed},
        judge_model=judge_model,
    )
    python = judge_python or judge.ensure_judge_env(offline, data_dir, uv=uv)
    progress(f"[judge] Martian steps 2, 2.5, 3 with judge {judge_model}")
    with Gateway(backend) as gw:
        outcome = judge.run_judge(
            workspace,
            python=python,
            gateway_url=gw.base_url,
            gateway_secret=gw.secret,
            judge_model=judge_model,
            meter=meter,
            urls=[r.pr.url for r in reviewed],
            log_dir=run_dir / "logs",
        )
    payload = _payload(
        dry_run=dry_run,
        started=started,
        prs=prs,
        reviewed=reviewed,
        outcome=outcome,
        meter=meter,
        estimate=estimate,
        judge_model=judge_model,
        max_usd=max_usd,
        pipeline=pipeline,
    )
    (run_dir / "martian.json").write_text(json.dumps(payload, indent=1), "utf-8")
    (run_dir / "martian.md").write_text(render_markdown(payload), "utf-8")
    payload["paths"] = {"json": str(run_dir / "martian.json"), "md": str(run_dir / "martian.md")}
    return payload


def _payload(
    *,
    dry_run: bool,
    started: datetime,
    prs: list[dataset.MartianPR],
    reviewed: list[ReviewedPR],
    outcome: judge.JudgeOutcome,
    meter: SpendMeter,
    estimate: CostEstimate,
    judge_model: str,
    max_usd: float,
    pipeline: str,
) -> dict:
    review_usd = sum(r.cost_usd for r in reviewed)
    judge_usd = meter.summary()["spent_usd"]
    return {
        "benchmark": "martian-code-review-bench-offline",
        "benchmark_commit": dataset.BENCH_COMMIT,
        "ido_version": __version__,
        "mode": "dry-run (FAKE LLM + FAKE judge)" if dry_run else "real",
        "measurement": not dry_run and outcome.completed,
        "pipeline": pipeline,
        "judge_model": judge_model,
        "started_at": started.strftime("%Y-%m-%d %H:%M UTC"),
        "finished_at": datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC"),
        "prs_selected": len(prs),
        "prs_reviewed": len(reviewed),
        "completed": outcome.completed,
        "stopped_reason": outcome.stopped_reason,
        "spend": {
            "max_usd": max_usd,
            "review_usd": round(review_usd, 6),
            "judge_usd": judge_usd,
            "total_usd": round(review_usd + judge_usd, 6),
            "judge_meter": meter.summary(),
        },
        "estimate": estimate.to_dict(),
        "scores_f1": {
            p: {t: _metrics_row(m) for t, m in tools.items()} for p, tools in outcome.scores.items()
        },
        "scores_f2": {
            p: {t: _metrics_row(m) for t, m in tools.items()}
            for p, tools in outcome.scores_f2.items()
        },
        "published_online_f1": PUBLISHED_ONLINE_F1,
        "per_pr": [
            {
                "url": r.pr.url,
                "case_id": r.pr.case_id,
                "source_repo": r.pr.source_repo,
                "golden": len(r.pr.comments),
                "findings_posted": r.findings,
                "comments": len(r.comments),
                "review_usd": round(r.cost_usd, 6),
                "error": r.error,
                "tp": outcome.ido_evaluations.get(r.pr.url, {}).get("tp"),
                "fp": outcome.ido_evaluations.get(r.pr.url, {}).get("fp"),
                "fn": outcome.ido_evaluations.get(r.pr.url, {}).get("fn"),
            }
            for r in reviewed
        ],
        "ido_evaluations": outcome.ido_evaluations,
        "logs": outcome.logs,
    }


FAKE_BANNER = (
    "> **DRY RUN: FAKE LLM + FAKE JUDGE. Not a score.** Ido reviewed with the offline "
    "static-echo provider and Martian's unmodified scripts talked to a word-overlap stand-in "
    "judge. This proves the harness runs end to end; the numbers mean nothing."
)


def render_markdown(payload: dict) -> str:
    lines = [
        f"# Martian Code Review Bench (offline): Ido - {payload['started_at']}",
        "",
        f"- mode `{payload['mode']}` · judge `{payload['judge_model']}` · pipeline "
        f"`{payload['pipeline']}` · ido `{payload['ido_version']}` · benchmark commit "
        f"`{payload['benchmark_commit'][:12]}`",
        f"- PRs reviewed {payload['prs_reviewed']}/{payload['prs_selected']} · completed "
        f"`{payload['completed']}`"
        + (f" · stopped: {payload['stopped_reason']}" if payload["stopped_reason"] else ""),
        f"- spend: review ${payload['spend']['review_usd']:.4f} + judge "
        f"${payload['spend']['judge_usd']:.4f} = ${payload['spend']['total_usd']:.4f} "
        f"(cap ${payload['spend']['max_usd']:.2f})",
        "- scored by Martian's own `step3_judge_comments.py` and `analysis/score_profiles.py`; "
        "other tools' rows are Martian's published evaluations for the same judge, restricted "
        "to the same PRs",
    ]
    if not payload["measurement"]:
        lines += ["", FAKE_BANNER]
    sections = [("F1", p, t) for p, t in payload["scores_f1"].items()]
    if payload["scores_f2"].get("core"):
        sections.append(("F2 (recall-weighted)", "core", payload["scores_f2"]["core"]))
    for title, profile, tools in sections:
        if not tools:
            continue
        lines += [
            "",
            f"## {title}, profile `{profile}`"
            + (" (Martian's default)" if profile == "core" else ""),
            "",
            "| rank | tool | precision | recall | F1 | F-beta | TP | FP | FN | PRs |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]
        ranked = sorted(tools.items(), key=lambda kv: -(kv[1] or {}).get("fbeta", 0))
        for n, (tool, m) in enumerate(ranked, 1):
            if not m:
                continue
            name = f"**{tool}**" if tool == judge.TOOL else tool
            lines.append(
                f"| {n} | {name} | {m['precision']}% | {m['recall']}% | {m['f1']}% | "
                f"{m['fbeta']}% | {m['tp']} | {m['fp']} | {m['fn']} | {m['prs']} |"
            )
    lines += [
        "",
        "Martian's ONLINE leaderboard F1 (quoted in the demo plan; a different PR set): "
        + ", ".join(f"{k} {v}%" for k, v in payload["published_online_f1"].items())
        + ". Compare Ido with the offline rows above, which share the PRs and the judge.",
        "",
        "## Per PR",
        "",
        "| PR | repo | golden | Ido findings | TP | FP | FN | review $ | error |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for r in payload["per_pr"]:
        lines.append(
            f"| {r['url']} | {r['source_repo']} | {r['golden']} | {r['findings_posted']} | "
            f"{r['tp']} | {r['fp']} | {r['fn']} | {r['review_usd']:.4f} | {r['error'] or ''} |"
        )
    return "\n".join(lines) + "\n"

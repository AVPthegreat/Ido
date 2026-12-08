"""`ido martian ...`: the Martian Code Review Bench harness (ido.bench.martian).

ido martian fetch [--limit N]          benchmark checkout + PR cases (free)
ido martian estimate [--limit N]       cost forecast, no paid call
ido martian run --dry-run              fake LLM + fake judge, 3 PRs, end to end
ido martian run --max-usd 10 [--yes]   real run (IDO_MARTIAN_BENCH_ENABLED=true)
ido martian clean                      delete every fetched / generated file
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from ido.core.errors import ConfigurationError


def _price(text: str) -> tuple[float, float]:
    try:
        a, b = (float(x) for x in text.split(","))
    except ValueError:
        raise argparse.ArgumentTypeError(
            "expected IN,OUT USD per million tokens, e.g. 5,25"
        ) from None
    if a < 0 or b < 0:
        raise argparse.ArgumentTypeError("prices must be >= 0")
    return a, b


def register(sub: Any) -> None:
    from ido.bench.martian import dataset, run

    p = sub.add_parser(
        "martian",
        help="Martian Code Review Bench (offline): review its PRs with Ido, score with "
        "Martian's own judge",
    )
    p.add_argument("action", choices=["fetch", "estimate", "run", "clean"])
    p.add_argument(
        "--data-dir",
        type=Path,
        default=dataset.DEFAULT_DATA_DIR,
        help=f"fetched data, judge venv and workspaces (default {dataset.DEFAULT_DATA_DIR})",
    )
    p.add_argument("--limit", type=int, default=None, help="first N PRs (round-robin by repo)")
    p.add_argument(
        "--pr", action="append", default=None, help="only this PR (url or case id); repeatable"
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="(run) fake LLM + fake judge, 3 PRs unless --limit/--pr: free, a plumbing check",
    )
    p.add_argument(
        "--max-usd",
        type=float,
        default=10.0,
        help="(run) HARD cap on total spend, review + judge (default $10)",
    )
    p.add_argument("--yes", action="store_true", help="(run) start a real run after the estimate")
    p.add_argument("--pipeline", choices=["multi", "single"], default="multi")
    p.add_argument(
        "--judge-model",
        default=None,
        help=f"MARTIAN_MODEL for their scripts (default {run.DEFAULT_JUDGE_MODEL}; its "
        "published results directory supplies the other tools' rows)",
    )
    p.add_argument(
        "--judge-base-url",
        default=run.DEFAULT_JUDGE_BASE_URL,
        help="OpenAI-compatible provider the gateway forwards to (default: Martian's API)",
    )
    p.add_argument(
        "--judge-upstream-model",
        default=None,
        help="model id sent upstream if it differs from --judge-model "
        "(e.g. claude-opus-4-5-20251101 for api.anthropic.com)",
    )
    p.add_argument(
        "--judge-key-env",
        default=run.DEFAULT_JUDGE_KEY_ENV,
        help=f"env var holding the judge provider key (default {run.DEFAULT_JUDGE_KEY_ENV})",
    )
    p.add_argument(
        "--judge-price",
        type=_price,
        default=run.DEFAULT_JUDGE_PRICE,
        help="judge USD per million tokens IN,OUT (default 5,25: Claude Opus 4.5 list price)",
    )
    p.add_argument("--results-dir", type=Path, default=run.DEFAULT_RESULTS_DIR)
    p.add_argument("--uv", default=None, help="uv binary for the judge venv (default: PATH/IDO_UV)")


def dispatch(args: argparse.Namespace) -> bool:
    if args.command != "martian":
        return False
    from ido.bench.martian import dataset, run
    from ido.bench.runner import SpendCeilingReached

    data_dir: Path = args.data_dir
    try:
        if args.action == "clean":
            freed = dataset.clean(data_dir)
            print(f"removed {data_dir} ({freed / 1e6:.1f} MB)")
        elif args.action == "fetch":
            _, prs, _ = run.prepare(data_dir, limit=args.limit, only=args.pr)
            print(
                f"{len(prs)} PRs ready in {dataset.cases_dir(data_dir)} "
                f"({dataset.dir_size(data_dir) / 1e6:.1f} MB under {data_dir})"
            )
        elif args.action == "estimate":
            _, prs, cases = run.prepare(data_dir, limit=args.limit, only=args.pr)
            est = run.estimate_cost(
                prs, cases, judge_price=args.judge_price, pipeline=args.pipeline
            )
            print(est.render(args.max_usd))
        else:
            payload = run.run_martian(
                data_dir=data_dir,
                dry_run=args.dry_run,
                limit=args.limit,
                only=args.pr,
                max_usd=args.max_usd,
                yes=args.yes,
                judge_model=args.judge_model,
                judge_base_url=args.judge_base_url,
                judge_upstream_model=args.judge_upstream_model,
                judge_api_key_env=args.judge_key_env,
                judge_price=args.judge_price,
                results_dir=args.results_dir,
                pipeline=args.pipeline,
                uv=args.uv,
            )
            if not payload.get("started", True):
                print("\nestimate only: add --yes to start the real run")
                return True
            _print_outcome(payload)
            if not payload["completed"]:
                sys.exit(1)
    except (run.MartianNotEnabled, SpendCeilingReached, ConfigurationError) as exc:
        raise SystemExit(f"martian: {exc}") from None
    return True


def _print_outcome(payload: dict) -> None:
    core = payload["scores_f1"].get("core", {})
    ido = core.get("ido")
    tag = "" if payload["measurement"] else "  [DRY RUN: fake LLM + fake judge, not a score]"
    if ido:
        print(
            f"ido (core, F1): P={ido['precision']}% R={ido['recall']}% F1={ido['f1']}% "
            f"TP={ido['tp']} FP={ido['fp']} FN={ido['fn']} PRs={ido['prs']}{tag}"
        )
    s = payload["spend"]
    print(
        f"spend: review ${s['review_usd']:.4f} + judge ${s['judge_usd']:.4f} "
        f"(cap ${s['max_usd']:.2f})"
    )
    if payload["stopped_reason"]:
        print(f"stopped: {payload['stopped_reason']}")
    for kind, path in payload.get("paths", {}).items():
        print(f"{kind:5s} {path}")

"""`ido` command line: version + check-config (grows per phase)."""

from __future__ import annotations

import argparse

from ido import __version__
from ido.core.errors import ConfigurationError


def _mask(value: str) -> str:
    return f"<set, {len(value)} chars>" if value else "<unset>"


def main() -> None:
    parser = argparse.ArgumentParser(prog="ido", description="Ido control CLI")
    parser.add_argument("--version", action="version", version=f"ido {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("check-config", help="Print resolved settings with secrets masked")

    review_local = sub.add_parser(
        "review-local", help="Run the full review pipeline on a local git diff (no GitHub)"
    )
    review_local.add_argument("--repo", default=".", help="Path to the git repo (default: cwd)")
    review_local.add_argument("--base", default="main", help="Base ref (default: main)")
    review_local.add_argument("--head", default="HEAD", help="Head ref (default: HEAD)")
    review_local.add_argument(
        "--out", default=None, help="Also write the markdown report to this file"
    )
    review_local.add_argument(
        "--cache", action="store_true", help="Use the LLM disk cache (free re-runs)"
    )
    review_local.add_argument(
        "--fake", action="store_true", help="Use a canned FakeLLM (offline demo, no API key)"
    )

    eval_run = sub.add_parser("eval", help="Run the tiny eval harness through the real pipeline")
    eval_run.add_argument("action", choices=["run"], help="only 'run' for now")
    eval_run.add_argument(
        "--dataset", default="eval/datasets/tiny", help="Dataset dir with case JSONs"
    )
    eval_run.add_argument(
        "--runs", type=int, default=1, help="Replays per case; report shows medians (default 1)"
    )
    eval_run.add_argument(
        "--llm",
        choices=["real", "oracle"],
        default="real",
        help="'real' uses IDO_LLM_* settings; 'oracle' is a simulated reviewer for "
        "machinery checks only (flagged in the report, never a baseline)",
    )
    eval_run.add_argument("--limit", type=int, default=None, help="Only the first N cases")
    eval_run.add_argument(
        "--results-dir", default="eval/results", help="Where dated reports are written"
    )
    eval_run.add_argument(
        "--no-db",
        action="store_true",
        help="Skip eval_runs/eval_case_results persistence (reports only)",
    )

    eval_compare = sub.add_parser(
        "eval-compare", help="Compare two eval run JSONs as a markdown table"
    )
    eval_compare.add_argument("a", help="older run JSON")
    eval_compare.add_argument("b", help="newer run JSON")

    from ido import cli_access

    cli_access.register(sub)

    args = parser.parse_args()

    if cli_access.dispatch(args):
        return
    if args.command == "check-config":
        from ido.core.config import get_settings

        settings = get_settings()
        print(f"app_env         = {settings.app_env}")
        print(f"log_level       = {settings.log_level}")
        print(f"log_format      = {settings.log_format}")
        print(f"database_url    = {settings.database_url}")
        print(f"redis_url       = {settings.redis_url}")
        print(f"api_host:port   = {settings.api_host}:{settings.api_port}")
        print(f"worker_queues   = {settings.worker_queues}")
        print(f"github.webhook_secret = {_mask(settings.github_webhook_secret)}")
        print(f"github.app_id        = {_mask(settings.github_app_id)}")
        print(f"llm.api_key           = {_mask(settings.llm_api_key)}")
        print(f"llm.base_url          = {settings.llm_base_url or '<unset>'}")
        print(f"llm.model             = {settings.llm_model or '<unset>'}")
        print(f"admin_token           = {_mask(settings.admin_token)}")

    elif args.command == "review-local":
        from ido.llm.client import FakeLLM, OpenAICompatibleClient
        from ido.review.local import run_local_review

        llm: OpenAICompatibleClient | FakeLLM
        if args.fake:
            from ido.llm.canned import CANNED_REVIEWER

            llm = CANNED_REVIEWER()
        else:
            llm = OpenAICompatibleClient(cache=args.cache or None)
        _, report = run_local_review(
            repo_path=args.repo, base=args.base, head=args.head, llm_client=llm
        )
        print(report)
        if args.out:
            from pathlib import Path

            Path(args.out).write_text(report, encoding="utf-8")
            print(f"\nreport written to {args.out}")

    elif args.command == "eval":
        from sqlalchemy.orm import sessionmaker

        from ido.db.session import get_engine
        from ido.eval.harness import run_eval
        from ido.llm.client import OpenAICompatibleClient
        from ido.llm.oracle import OracleLLM

        if args.llm == "oracle":
            eval_llm: OpenAICompatibleClient | OracleLLM = OracleLLM()
            simulated = True
        else:
            try:
                eval_llm = OpenAICompatibleClient(
                    cache=True  # caching is safe: prompts are hashed
                )
            except ConfigurationError as exc:
                raise SystemExit(
                    f"eval with a real LLM needs provider settings: {exc}\n"
                    "set IDO_LLM_API_KEY / IDO_LLM_MODEL in .env, "
                    "or use --llm oracle for a machinery-only smoke run"
                ) from None
            simulated = False

        session = sessionmaker(bind=get_engine(), expire_on_commit=False)()
        try:
            outcome = run_eval(
                session,
                dataset_dir=args.dataset,
                llm=eval_llm,
                runs=args.runs,
                limit=args.limit,
                results_dir=args.results_dir,
                simulated=simulated,
                persist=not args.no_db,
            )
        finally:
            if not args.no_db:
                session.close()
        print(outcome["report"])
        print(f"markdown: {outcome['markdown_path']}")
        print(f"json:     {outcome['json_path']}")

    elif args.command == "eval-compare":
        from ido.eval.compare import render_compare

        print(render_compare(args.a, args.b))


if __name__ == "__main__":
    main()

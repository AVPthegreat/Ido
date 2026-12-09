"""`ido` command line: version + check-config (grows per phase)."""

from __future__ import annotations

import argparse

from ido import __version__
from ido.core.errors import ConfigurationError


def _mask(value: str) -> str:
    return f"<set, {len(value)} chars>" if value else "<unset>"


_SECRET_QUERY_KEYS = (
    "password",
    "passwd",
    "pwd",
    "secret",
    "token",
    "key",
    "auth",
    "sig",
    "code",
    "credential",
    "session",
)


def _mask_params(params: str) -> str:
    parts = []
    for item in params.split("&"):
        k, eq, _v = item.partition("=")
        secret = eq and any(word in k.lower() for word in _SECRET_QUERY_KEYS)
        parts.append(f"{k}=****" if secret else item)
    return "&".join(parts)


def mask_url(url: str | None) -> str:
    """A URL with any password (and secret-looking query values) replaced by ****.

    `postgresql+psycopg://ido:s3cret@db:5432/ido` -> `postgresql+psycopg://ido:****@db:5432/ido`.
    The password is found by the LAST '@' before the query, so a password containing
    '@', ':' or '/' is still fully hidden (when in doubt, more is masked, never less).
    A user name with no password (`https://ghp_token@host`) is often a token itself, so it is
    masked too. Secret-looking query and fragment values (`?token=`, `#sig=`) are masked.
    """
    if not url:
        return "<unset>"
    scheme, sep, rest = url.partition("://")
    if not sep:
        scheme, rest = "", url
    rest, hash_, fragment = rest.partition("#")
    rest, qmark, query = rest.partition("?")
    if "@" in rest:
        creds, _, host = rest.rpartition("@")
        user, colon, _password = creds.partition(":")
        rest = f"{user}:****@{host}" if colon else f"****@{host}"
    if qmark:
        rest = f"{rest}?{_mask_params(query)}"
    if hash_:
        rest = f"{rest}#{_mask_params(fragment) if '=' in fragment else fragment}"
    return f"{scheme}{sep}{rest}"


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
        "--fake",
        action="store_true",
        help="Canned per-stage answers anchored to the shipped demo diff (offline, no key). "
        "On any other diff the gate rejects them; use `ido demo` for the full offline demo.",
    )
    review_local.add_argument(
        "--pipeline", choices=["single", "multi"], default=None, help="Override IDO_PIPELINE"
    )

    demo = sub.add_parser(
        "demo", help="Offline end-to-end demo on the shipped diff (canned model answers)"
    )
    demo.add_argument("--pipeline", choices=["single", "multi"], default="multi")
    demo.add_argument("--dir", default=None, help="Build the demo repo here (default: temp dir)")
    demo.add_argument("--out", default=None, help="Also write the markdown report to this file")

    teach_demo = sub.add_parser(
        "teaching-demo",
        help="Offline teaching-mode showcase: student PRs -> tutor comments + faculty view "
        "(canned model answers, temp database, no network)",
    )
    teach_demo.add_argument(
        "--dir", default=None, help="Sample directory (default: examples/teaching-demo)"
    )
    teach_demo.add_argument("--json", action="store_true", help="Print JSON instead of text")

    eval_run = sub.add_parser(
        "eval", help="Benchmark Ido on the labelled known-bug PR dataset (spec BR-010)"
    )
    eval_run.add_argument(
        "action",
        choices=["run", "tiny"],
        help="'run' = the bench_v1 benchmark; 'tiny' = the old 14-case smoke harness",
    )
    eval_run.add_argument("--dataset", default=None, help="Dataset dir with case JSONs")
    eval_run.add_argument(
        "--config",
        default="static,single,multi",
        help="Comma list of: static (Semgrep/CodeQL only), signals (built-in regexes), "
        "single, multi, multi-mcp, pragent, first-file, smallest-file (trivial baselines)",
    )
    eval_run.add_argument(
        "--split", choices=["all", "tuning", "heldout"], default="all", help="Dataset split"
    )
    eval_run.add_argument(
        "--runs", type=int, default=1, help="(tiny only) replays per case; medians reported"
    )
    eval_run.add_argument(
        "--llm",
        choices=["real", "fake", "oracle"],
        default="real",
        help="'real' uses IDO_LLM_*; 'fake' is the offline static-echo provider (plumbing "
        "check, never a result); 'oracle' only for 'tiny'",
    )
    eval_run.add_argument("--limit", type=int, default=None, help="Only the first N cases")
    eval_run.add_argument(
        "--max-usd",
        type=float,
        default=10.0,
        help="(run, --llm real) stop the benchmark once recorded spend passes this (default $10)",
    )
    eval_run.add_argument(
        "--repeats",
        type=int,
        default=1,
        help="(run) review every case N times per LLM configuration; reports the mean and "
        "95%% CI across runs (run-to-run noise). --max-usd counts every repeat",
    )
    eval_run.add_argument("--results-dir", default=None, help="Where reports are written")
    eval_run.add_argument(
        "--pragent-python", default=None, help="PR-Agent venv python (or IDO_PRAGENT_PYTHON)"
    )
    eval_run.add_argument(
        "--no-db",
        action="store_true",
        help="(tiny only) skip eval_runs/eval_case_results persistence",
    )

    eval_compare = sub.add_parser(
        "eval-compare", help="Compare two eval run JSONs as a markdown table"
    )
    eval_compare.add_argument("a", help="older run JSON")
    eval_compare.add_argument("b", help="newer run JSON")

    from ido import cli_access, cli_prodfix

    cli_access.register(sub)
    cli_prodfix.register(sub)
    from ido import cli_martian

    cli_martian.register(sub)
    from ido import cli_demo_day

    cli_demo_day.register(sub)
    mcp_cmd = sub.add_parser(
        "mcp", help="Ido's MCP context server (for Claude Code / Desktop or any MCP client)"
    )
    mcp_cmd.add_argument("action", choices=["serve", "tools"], help="serve over stdio / list tools")
    mcp_cmd.add_argument("rest", nargs=argparse.REMAINDER, help="server options (see --help)")

    args = parser.parse_args()

    if cli_access.dispatch(args) or cli_prodfix.dispatch(args):
        return
    if cli_martian.dispatch(args) or cli_demo_day.dispatch(args):
        return
    if args.command == "check-config":
        from ido.core.config import get_settings

        settings = get_settings()
        print(f"app_env         = {settings.app_env}")
        print(f"log_level       = {settings.log_level}")
        print(f"log_format      = {settings.log_format}")
        print(f"database_url    = {mask_url(settings.database_url)}")
        print(f"redis_url       = {mask_url(settings.redis_url)}")
        print(f"api_host:port   = {settings.api_host}:{settings.api_port}")
        print(f"worker_queues   = {settings.worker_queues}")
        print(f"github.webhook_secret = {_mask(settings.github_webhook_secret)}")
        print(f"github.app_id        = {_mask(settings.github_app_id)}")
        print(f"llm.api_key           = {_mask(settings.llm_api_key)}")
        print(f"llm.base_url          = {mask_url(settings.llm_base_url)}")
        print(f"llm.model             = {settings.llm_model or '<unset>'}")
        print(f"admin_token           = {_mask(settings.admin_token)}")
        print(f"pipeline              = {settings.pipeline}")
        print(f"static_only           = {settings.static_only}")
        from ido.llm.router import ROLES, model_for_role

        for role in ROLES:
            print(f"llm.route.{role:<9}    = {model_for_role(role, settings)}")
        print(
            f"caps: ${settings.max_usd_per_run:.2f}/review, "
            f"{settings.max_tokens_per_run} tokens/review, ${settings.max_usd_per_day:.2f}/day, "
            f"${settings.max_usd_per_month:.2f}/month, "
            f"${settings.max_usd_per_installation_day:.2f}/installation/day"
        )
        print(f"proof.enabled         = {settings.proof_enabled}")
        from ido.proof.stage import proof_sandbox_warning, sandbox_label

        print(f"proof.sandbox         = {sandbox_label(settings)}")
        from ido.proof.stage import runtime_report

        runtime = runtime_report(settings)  # one Redis read, shared with the warning
        _, runtime_check = runtime
        if runtime_check:
            print(f"proof.runtime_check   = {runtime_check}")
        if settings.proof_enabled:
            from ido.proof.jobs import proof_queue_name, proof_worker_warning

            print(f"proof.queue           = {proof_queue_name(settings)}")
            for warning in (
                proof_worker_warning(settings),
                proof_sandbox_warning(settings, report=runtime),
            ):
                if warning:
                    print(f"WARNING: {warning}")

    elif args.command == "review-local":
        from ido.review.local import run_local_review

        _set_pipeline(args.pipeline)
        if args.fake:
            from ido.demo import demo_llm

            _, report = run_local_review(
                repo_path=args.repo, base=args.base, head=args.head, llm_client=demo_llm()
            )
        else:
            from ido.llm.router import build_router

            try:
                router = build_router(cache=args.cache or None)
            except ConfigurationError as exc:
                raise SystemExit(str(exc)) from None
            _, report = run_local_review(
                repo_path=args.repo, base=args.base, head=args.head, router=router, budgeted=True
            )
        print(report)
        if args.out:
            from pathlib import Path

            Path(args.out).write_text(report, encoding="utf-8")
            print(f"\nreport written to {args.out}")

    elif args.command == "demo":
        import os
        import tempfile
        from pathlib import Path

        from ido.demo import demo_llm, make_demo_repo
        from ido.review.local import run_local_review

        _set_pipeline(args.pipeline)
        # the canned demo shows the agents even on a static-only deployment
        os.environ["IDO_STATIC_ONLY"] = "false"
        from ido.core.config import get_settings

        get_settings.cache_clear()
        with tempfile.TemporaryDirectory(prefix="ido-demo-") as tmp:
            repo = make_demo_repo(Path(args.dir) if args.dir else Path(tmp) / "payments-demo")
            _, report = run_local_review(
                repo_path=str(repo), base="main", head="feature", llm_client=demo_llm()
            )
        banner = (
            f"OFFLINE DEMO ({args.pipeline} pipeline): model answers are canned and anchored "
            "to the shipped diff; parsing, gates, verdict handling, storage and audit are real."
        )
        print(banner + "\n\n" + report)
        if args.out:
            Path(args.out).write_text(report, encoding="utf-8")
            print(f"\nreport written to {args.out}")
    elif args.command == "teaching-demo":
        from ido.teaching.showcase import main as teaching_demo

        raise SystemExit(teaching_demo(args.dir, as_json=args.json))
    elif args.command == "eval" and args.action == "run":
        from ido.bench.runner import run_bench

        if args.llm == "oracle":
            raise SystemExit("--llm oracle exists only for 'ido eval tiny'")
        try:
            outcome = run_bench(
                dataset_dir=args.dataset or "eval/datasets/bench_v1",
                configs=[c.strip() for c in args.config.split(",") if c.strip()],
                llm_mode=args.llm,
                split=args.split,
                limit=args.limit,
                results_dir=args.results_dir or "eval/results/bench",
                pragent_python=args.pragent_python,
                max_usd=args.max_usd,
                repeats=args.repeats,
            )
        except (ConfigurationError, RuntimeError, ValueError) as exc:
            raise SystemExit(
                f"benchmark not run: {exc}\n"
                "real LLM runs need IDO_LLM_MODEL (+ IDO_LLM_API_KEY, IDO_LLM_BASE_URL); "
                "use --llm fake for an offline plumbing check"
            ) from None
        for name, c in outcome["configs"].items():
            o = c["overall"]
            tag = "" if c["measurement"] else "  [FAKE provider: not a measurement]"
            print(
                f"{name:10s} P={o['precision']} R={o['recall']} F1={o['f1']} "
                f"FPR={o['fpr_clean_prs']} grounding={o['line_grounding']} "
                f"p50={o['latency_ms_p50']}ms usd/review={o['cost_usd_per_review']}{tag}"
            )
            stats = c.get("repeat_stats")
            if stats:
                f1 = stats["overall"]["f1"]
                print(f"{'':10s} {stats['runs']} runs: F1 mean={f1['mean']} 95% CI={f1['ci95']}")
        for kind, path in outcome["paths"].items():
            print(f"{kind:9s} {path}")

    elif args.command == "eval":
        from sqlalchemy.orm import sessionmaker

        from ido.db.session import get_engine
        from ido.eval.harness import run_eval
        from ido.llm.client import LLMClient
        from ido.llm.oracle import OracleLLM
        from ido.llm.router import ModelRouter, build_router

        eval_router: ModelRouter | None = None
        if args.llm == "oracle":
            eval_llm: LLMClient = OracleLLM()
            simulated = True
        elif args.llm == "fake":
            raise SystemExit("--llm fake is for 'ido eval run'; tiny supports real or oracle")
        else:
            try:
                # the worker's per-agent routing (TR-005); caching is safe:
                # prompts are hashed
                eval_router = build_router(cache=True)
                eval_llm = eval_router.default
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
                dataset_dir=args.dataset or "eval/datasets/tiny",
                llm=eval_llm,
                runs=args.runs,
                limit=args.limit,
                results_dir=args.results_dir or "eval/results",
                simulated=simulated,
                persist=not args.no_db,
                router=eval_router,
            )
        finally:
            if not args.no_db:
                session.close()
        print(outcome["report"])
        print(f"markdown: {outcome['markdown_path']}")
        print(f"json:     {outcome['json_path']}")

    elif args.command == "mcp":
        if args.action == "serve":
            from ido.mcp.server import main as serve_main

            serve_main(args.rest)
        else:
            from ido.mcp.server import build_server
            from ido.mcp.tools import IdoContextTools, LocalGitSource

            server = build_server(IdoContextTools(source=LocalGitSource(".")))
            from ido.mcp.client import McpContextClient

            for name in McpContextClient(server).list_tool_names():
                print(name)

    elif args.command == "eval-compare":
        from ido.eval.compare import render_compare

        print(render_compare(args.a, args.b))


def _set_pipeline(pipeline: str | None) -> None:
    if pipeline:
        import os

        from ido.core.config import get_settings

        os.environ["IDO_PIPELINE"] = pipeline
        get_settings.cache_clear()


if __name__ == "__main__":
    main()

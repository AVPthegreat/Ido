"""`ido` command line: version + check-config (grows per phase)."""

from __future__ import annotations

import argparse

from ido import __version__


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

    args = parser.parse_args()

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


if __name__ == "__main__":
    main()

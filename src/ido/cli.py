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


if __name__ == "__main__":
    main()

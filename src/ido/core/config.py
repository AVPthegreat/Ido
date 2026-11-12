"""Central configuration via pydantic-settings.

Every value maps to an environment variable prefixed IDO_ (e.g. IDO_DATABASE_URL)
or to a key in a local .env file. Secrets are never hardcoded; see .env.example.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="IDO_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Environment
    app_env: str = "dev"  # dev | test | prod
    log_level: str = "INFO"
    log_format: str = "text"  # text | json

    # Infrastructure
    database_url: str = "postgresql+psycopg://ido:ido@localhost:5432/ido"
    redis_url: str = "redis://localhost:6379/0"
    api_host: str = "0.0.0.0"
    api_port: int = 8000

    # GitHub App (used from Phase 1; declared now so .env has one home)
    github_webhook_secret: str = ""
    github_app_id: str = ""
    github_private_key_path: str = ""

    # LLM provider (used from Phase 1)
    llm_api_key: str = ""
    llm_base_url: str = ""
    llm_model: str = ""
    llm_timeout: float = 120.0
    llm_temperature: float = 0.1
    llm_cache: bool = False  # disk cache keyed by prompt hash (dev loops)

    # Model routing (Phase 4). Empty = reuse llm_model. Cross-model
    # verification (verifier from a different family) avoids correlated
    # errors — set e.g. IDO_LLM_MODEL_VERIFIER to another provider's model.
    llm_model_triage: str = ""
    llm_model_verifier: str = ""
    llm_model_judge: str = ""

    # Review pipeline: "single" (Phase 1 reviewer) or "multi" (Phase 4
    # triage -> specialists -> G0 -> G2 verifier -> judge). Flip to multi
    # once the eval harness shows non-regression vs the single baseline.
    pipeline: str = "single"  # env: IDO_PIPELINE

    # GitHub: App credentials, or a PAT for local dev (installation auth skipped)
    github_token: str = ""

    # Review knobs (plan Section 8/9)
    review_min_confidence: float = 0.55
    review_max_inline_comments: int = 8

    # Context builder (Phase 6): v0 = diff only; v1 adds related-file
    # tracing (imports of changed modules fetched at head, budgeted)
    context_version: str = "v0"
    related_files_max: int = 3

    # MCP context layer (spec TRD "Agent tooling: MCP"). When on, the agents'
    # context (related files, static hits, repo learnings) is gathered through
    # Ido's MCP server instead of direct glue. Transport: "stdio" starts
    # `python -m ido.mcp.server` per review (production); "inprocess" uses the
    # SDK's in-memory transport. Fakes/local sources always use inprocess.
    context_via_mcp: bool = False  # env: IDO_CONTEXT_VIA_MCP
    mcp_transport: str = "stdio"  # env: IDO_MCP_TRANSPORT
    mcp_timeout_seconds: float = 60.0

    # Benchmark (spec BR-010): where `ido eval run` writes reports and latest.json,
    # which GET /api/eval/bench/latest serves to the dashboard
    bench_results_dir: str = "eval/results/bench"

    # Learnings v0 (Phase 6): remember verifier-rejected findings per repo
    # and suppress near-identical repeat candidates
    learnings_enabled: bool = True

    # Fix workflow (plan Section 12)
    fix_max_patch_lines: int = 200  # size cap for generated patches
    fix_preview_days: int = 7  # preview approval window
    fix_branch_prefix: str = "ido/fix/"  # the ONLY refs Ido ever creates

    # Budget & resource caps (enforced from Phase 1)
    max_usd_per_run: float = 0.75
    max_usd_per_installation_day: float = 5.00
    max_changed_lines: int = 1500
    max_files: int = 60
    llm_fallback_model: str = ""  # optional, e.g. ollama/codellama

    # Ops
    admin_token: str = ""
    worker_queues: str = "review,fix"
    paused: bool = False  # IDO_PAUSED=true: global kill switch, drops new jobs


@lru_cache
def get_settings() -> Settings:
    """Cached settings accessor — override in tests by clearing the cache."""
    return Settings()

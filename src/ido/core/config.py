"""Central configuration via pydantic-settings.

Every value maps to an environment variable prefixed IDO_ (e.g. IDO_DATABASE_URL)
or to a key in a local .env file. Secrets are never hardcoded; see .env.example.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# IDO_PROOF_DOCKER_RUNTIME: "" = Docker's default (runc), runsc = gVisor
PROOF_DOCKER_RUNTIMES = ("", "runc", "runsc")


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
    # Postgres only (red team: a hung database used to hang webhooks and /readyz
    # until the OS TCP timeout). 0 turns either one off. Migrations (alembic) use
    # their own engine and are not limited.
    db_connect_timeout_seconds: int = 5  # env: IDO_DB_CONNECT_TIMEOUT_SECONDS
    db_statement_timeout_ms: int = 60_000  # env: IDO_DB_STATEMENT_TIMEOUT_MS
    redis_url: str = "redis://localhost:6379/0"
    api_host: str = "0.0.0.0"
    api_port: int = 8000

    # GitHub App (used from Phase 1; declared now so .env has one home)
    github_webhook_secret: str = ""
    github_app_id: str = ""
    github_private_key_path: str = ""

    # LLM provider, called through LiteLLM (TRD: "LiteLLM multi-provider
    # abstraction"). Model ids use LiteLLM's "<provider>/<model>" form, e.g.
    # anthropic/claude-haiku-5-5. IDO_LLM_API_KEY is passed to the provider;
    # IDO_LLM_BASE_URL is optional (proxies, OpenAI-compatible gateways).
    llm_api_key: str = ""
    llm_base_url: str = ""
    # Default / fallback model for any role without its own setting, and the
    # model of the single-pipeline reviewer.
    llm_model: str = "anthropic/claude-sonnet-5-5"
    llm_timeout: float = 90.0  # seconds per provider call
    llm_max_retries: int = 3  # retries on 429 / 5xx / connection errors
    llm_retry_base_seconds: float = 1.0  # exponential backoff base (1, 2, 4 ... + jitter)
    llm_max_output_tokens: int = 4096
    llm_temperature: float = 0.1  # only sent to models that accept sampling params
    llm_cache: bool = False  # disk cache keyed by prompt hash (dev/test loops)

    # TR-005 model routing per agent. Empty = use llm_model. Defaults follow
    # the TRD table: deep reasoning (security, the G2 verifier) on Sonnet,
    # cheap/fast agents (triage, logic, quality, judge) on Haiku.
    llm_model_triage: str = "anthropic/claude-haiku-5-5"
    llm_model_security: str = "anthropic/claude-sonnet-5-5"
    llm_model_logic: str = "anthropic/claude-haiku-5-5"
    llm_model_quality: str = "anthropic/claude-haiku-5-5"
    llm_model_verifier: str = "anthropic/claude-sonnet-5-5"
    llm_model_judge: str = "anthropic/claude-haiku-5-5"
    llm_model_fix: str = "anthropic/claude-sonnet-5-5"
    llm_model_proof: str = "anthropic/claude-sonnet-5-5"  # writes proof tests (ido.proof)
    # Optional JSON price overrides in USD per 1M tokens, e.g.
    # {"anthropic/claude-haiku-5-5": {"input": 0.10, "output": 0.50}}.
    # Without an override, LiteLLM's price map is used; unknown models are
    # charged the conservative fallback rate so caps can never be bypassed.
    llm_price_overrides: str = ""
    llm_unknown_input_usd_per_mtok: float = 10.0
    llm_unknown_output_usd_per_mtok: float = 50.0

    # Review pipeline: "multi" (default: triage -> security/logic/quality
    # specialists -> G0 -> G2 verifier -> judge) or "single" (one reviewer).
    pipeline: str = "multi"  # env: IDO_PIPELINE
    # Reviewer system prompt: "v2" (reviewer.md) or "v3" (reviewer_v3.md +
    # per-language checklists for the languages in the diff)
    review_prompt: str = "v3"  # env: IDO_REVIEW_PROMPT
    # Multi-agent policy: "v1" original; "v2" = specialists get the v3
    # addendum + language checklists, correctness and security always run on
    # code PRs, and the calibrated verifier (verifier_v2.md)
    multi_policy: str = "v2"  # env: IDO_MULTI_POLICY

    # GitHub: App credentials, or a PAT for local dev (installation auth skipped)
    github_token: str = ""

    # Review knobs (plan Section 8/9)
    # G0 confidence floor. Unset = by prompt calibration: 0.65 for the
    # calibrated prompts (single reviewer v3, multi policy v2; chosen on the
    # real_v2 tuning split), 0.55 for the original ones. A set value wins.
    review_min_confidence: float | None = None  # env: IDO_REVIEW_MIN_CONFIDENCE
    review_max_inline_comments: int = 8
    # GitHub check run per review (review/check_run.py, docs/comments.md).
    # Off by default: the GitHub App needs the "Checks: read and write"
    # permission. fail_on = lowest severity that makes the check "failure"
    # (critical | high | medium | low | never); below it the check is "neutral".
    check_run_enabled: bool = False  # env: IDO_CHECK_RUN_ENABLED
    check_run_fail_on: Literal["critical", "high", "medium", "low", "never"] = "critical"
    # Conclusion when the review did NOT fully run (model down, budget spent, PR too
    # big, items dropped from the model's answer). Branch protection treats both
    # `neutral` and `success` as a pass, so the default is `failure`: a required Ido
    # check must not let an unreviewed PR through (docs/BREAK_REPORT.md row 1).
    # env: IDO_CHECK_INCOMPLETE_CONCLUSION
    check_incomplete_conclusion: Literal["failure", "neutral", "action_required"] = "failure"
    # G0: reject findings whose quoted evidence is not in the changed hunks
    review_require_evidence: bool = True
    # G0 policy: "v1" original; "v2" clamps an anchor that spills outside its
    # hunk to the overlap (instead of rejecting a real finding over two
    # hunks) and accepts removed top-level lines quoted with their "-" marker
    gate_policy: str = "v2"  # env: IDO_GATE_POLICY

    # Context builder (Phase 6): v0 = diff only; v1 adds related-file
    # tracing (imports of changed modules fetched at head, budgeted)
    context_version: str = "v0"
    related_files_max: int = 3
    # Surrounding code (review/surrounding.py): lines of the head file shown
    # above and below each hunk, read-only, as extra context for every agent.
    # 0 = off (the diff's 3 context lines only). Total capped per review.
    # Defaults 12/120 since quality v2 (docs/report/improvements.md).
    context_surrounding_lines: int = 12  # env: IDO_CONTEXT_SURROUNDING_LINES
    context_surrounding_max_lines: int = 120  # env: IDO_CONTEXT_SURROUNDING_MAX_LINES
    # Repository context beyond the diff (review/repo_context.py): the
    # definitions of symbols the diff calls or removes, and the callers of
    # functions it changes or removes, from other files of the repository at
    # the PR head. Read-only (findings still anchor on diff lines), budgeted
    # in tokens and GitHub calls, cached per commit. `.ido.yml`
    # `repo_context: false` turns it off for one repository. Off by default
    # until the paired pilot (scripts/repo_context_pilot.py) has been run on
    # real models: its effect on precision/recall is not measured yet.
    repo_context: bool = False  # env: IDO_REPO_CONTEXT
    repo_context_max_tokens: int = 3000  # env: IDO_REPO_CONTEXT_MAX_TOKENS (extra input tokens)
    # GitHub contents/directory calls per review (cache hits are free)
    repo_context_max_calls: int = 10  # env: IDO_REPO_CONTEXT_MAX_CALLS
    # GitHub code-search calls per review (own ~10/min limit); 0 = never search
    repo_context_max_searches: int = 2  # env: IDO_REPO_CONTEXT_MAX_SEARCHES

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
    # The real-world benchmark (real_v1): summary.json, served by GET /api/eval/real/summary
    real_results_dir: str = "eval/results/real"

    # Learnings v0 (Phase 6): remember verifier-rejected findings per repo
    # and suppress near-identical repeat candidates
    learnings_enabled: bool = True
    # Do not post again a finding already posted on an earlier commit of the
    # same PR that is still open (verify/repeats.py); listed in the summary.
    review_skip_repeats: bool = True  # env: IDO_REVIEW_SKIP_REPEATS
    # Incremental re-review on push (review/incremental.py): a push to a PR
    # that Ido already reviewed sends only the PR-diff hunks changed since the
    # last reviewed commit to the agents. Full review on force-push, rebase,
    # base change, or when the incremental diff is not smaller.
    incremental_review: bool = True  # env: IDO_INCREMENTAL_REVIEW
    # Per-PR cost guard for push-triggered reviews (0 = no limit). A forced
    # `/ido review` (author or writer) or a manual re-analyze is not limited.
    rereview_max_per_hour: int = 6  # env: IDO_REREVIEW_MAX_PER_HOUR
    rereview_max_usd_per_pr: float = 1.00  # env: IDO_REREVIEW_MAX_USD_PER_PR
    # A forced review of a head that already got one this many minutes ago
    # is skipped (stops `/ido review` spam from burning the shared caps).
    forced_review_cooldown_minutes: int = 10  # env: IDO_FORCED_REVIEW_COOLDOWN_MINUTES
    # Debounce: a queued review defers to a newer job of the same PR only if
    # that job was enqueued within this window (a lost job must not block).
    review_debounce_minutes: int = 15  # env: IDO_REVIEW_DEBOUNCE_MINUTES

    # Fix workflow (plan Section 12)
    fix_max_patch_lines: int = 200  # size cap for generated patches
    fix_preview_days: int = 7  # preview approval window
    fix_branch_prefix: str = "ido/fix/"  # the ONLY refs Ido ever creates

    # Production error -> fix PR -> guarded auto-merge (src/ido/prodfix,
    # docs/prodfix.md). Everything is OFF by default. The intake endpoint
    # answers 404 until IDO_PRODFIX_ENABLED=true AND IDO_PRODFIX_SECRETS_KEY is
    # set; each repository then needs its own key (`ido prodfix keys create`).
    prodfix_enabled: bool = False  # env: IDO_PRODFIX_ENABLED
    # Master key that encrypts the per-repository webhook secrets at rest
    # (Fernet; any random string of 32+ characters). Never logged.
    prodfix_secrets_key: str = ""  # env: IDO_PRODFIX_SECRETS_KEY
    prodfix_max_body_bytes: int = 256 * 1024  # env: IDO_PRODFIX_MAX_BODY_BYTES
    # a signed delivery older (or newer) than this is refused as a replay
    prodfix_signature_max_age_seconds: int = 300  # env: IDO_PRODFIX_SIGNATURE_MAX_AGE_SECONDS
    # rate limits, counted only AFTER the signature checks out
    prodfix_rate_limit_per_minute: int = 60  # env: IDO_PRODFIX_RATE_LIMIT_PER_MINUTE (per key)
    # all repositories of one installation together
    # env: IDO_PRODFIX_RATE_LIMIT_PER_INSTALLATION_MINUTE
    prodfix_rate_limit_per_installation_minute: int = 120
    # Optional pre-auth per-IP limit. Only applied when the reverse proxy sets
    # this header to the real client address (e.g. "x-real-ip"); the socket
    # peer is the proxy, so keying on it would let one sender lock out all.
    prodfix_trusted_ip_header: str = ""  # env: IDO_PRODFIX_TRUSTED_IP_HEADER
    prodfix_ip_rate_limit_per_minute: int = 120  # env: IDO_PRODFIX_IP_RATE_LIMIT_PER_MINUTE
    # distinct new errors per repository per UTC day that may start a fix job
    prodfix_max_fixes_per_repo_day: int = 5  # env: IDO_PRODFIX_MAX_FIXES_PER_REPO_DAY
    # Hard off: true = Ido never auto-merges. The LIVE switch is the database
    # (`ido prodfix kill-switch on`, POST /api/admin/prodfix/kill-switch), read
    # on every merge decision; this env var only adds an off that needs a restart.
    prodfix_kill_switch: bool = False  # env: IDO_PRODFIX_KILL_SWITCH
    prodfix_auto_merge_threshold: float = 0.90  # env: IDO_PRODFIX_AUTO_MERGE_THRESHOLD
    # changed (+/-) lines of the fix PLUS the lines of the added regression test
    prodfix_auto_merge_max_diff_lines: int = 60  # env: IDO_PRODFIX_AUTO_MERGE_MAX_DIFF_LINES
    # how long the merge check waits for required CI checks before handing to a human
    prodfix_ci_wait_minutes: int = 30  # env: IDO_PRODFIX_CI_WAIT_MINUTES
    prodfix_ci_poll_seconds: int = 60  # env: IDO_PRODFIX_CI_POLL_SECONDS
    # who may produce a required check: comma-separated GitHub App slugs or
    # numeric app ids (check runs) and commit-status creator logins. A
    # same-name check from any other app is ignored. .ido.yml
    # prodfix.required_check_apps replaces this list for one repository.
    prodfix_required_check_apps: str = "github-actions"  # env: IDO_PRODFIX_REQUIRED_CHECK_APPS
    # webhook replay cache (shared by every API worker, in Redis). The TTL
    # actually used is prodfix_replay_ttl_effective: never shorter than the
    # signature window, or a captured delivery could be replayed after its
    # cache entry expired while its timestamp is still accepted.
    prodfix_replay_ttl_seconds: int = 600  # env: IDO_PRODFIX_REPLAY_TTL_SECONDS
    # Errors that arrive through the Sentry integration NEVER auto-merge (a
    # Sentry-scheme key; docs/prodfix.md "Origin"). There is no setting to
    # lift that: the old IDO_PRODFIX_SENTRY_SERVER_PROJECTS allowlist was
    # removed and is ignored if still set.
    # An error's release may be at most this many commits behind the default
    # branch head for auto-merge (and every frame file must be unchanged since
    # it); older = PR only.
    prodfix_release_max_behind: int = 50  # env: IDO_PRODFIX_RELEASE_MAX_BEHIND
    # Sandbox for the regression test and the repo's tests: the shared
    # Landlock + seccomp jail (ido.proof.sandbox), fail closed. Host-level jail
    # settings (min Landlock ABI, cgroup parent, separate uid, process and
    # scratch caps) are the IDO_PROOF_* ones; Landlock is always required here.
    prodfix_sandbox_timeout_seconds: int = 120  # env: IDO_PRODFIX_SANDBOX_TIMEOUT_SECONDS
    prodfix_sandbox_memory_mb: int = 1024  # env: IDO_PRODFIX_SANDBOX_MEMORY_MB
    prodfix_tarball_max_bytes: int = 50 * 1024 * 1024  # env: IDO_PRODFIX_TARBALL_MAX_BYTES

    # Budget & resource caps (BR-009 cost constraint; enforced in
    # ido.llm.budget). When a cap is hit the review degrades to static-only
    # and says so on the PR; spend is recorded per call in llm_spend.
    max_usd_per_run: float = 0.50  # per review job
    max_tokens_per_run: int = 250_000  # per review job, prompt + completion
    max_usd_per_day: float = 2.00  # all installations, UTC day
    max_usd_per_month: float = 15.00  # all installations, UTC calendar month
    max_usd_per_installation_day: float = 1.00
    max_changed_lines: int = 1500
    max_files: int = 60
    # Spec "Diff Ingestion Limits & Guardrails": diffs over 1,000 changed
    # lines or 20 files skip the LLM agents entirely and fall back to static
    # analysis only, with a summary note on the PR saying why.
    full_review_max_lines: int = 1000  # env: IDO_FULL_REVIEW_MAX_LINES
    full_review_max_files: int = 20  # env: IDO_FULL_REVIEW_MAX_FILES
    # Chunked review (review/chunked.py, docs/adr/0001-chunked-review.md): a
    # PR over the full-review limit is split into risk-ranked chunks that each
    # get the multi-agent review, merged into ONE posted review. Off = the old
    # static-only fallback. Multi pipeline only (the single pipeline is the
    # A/B baseline and keeps the static-only fallback).
    chunked_review: bool = True  # env: IDO_CHUNKED_REVIEW
    chunk_lines: int = 600  # env: IDO_CHUNK_LINES, changed lines per chunk
    chunk_files: int = 15  # env: IDO_CHUNK_FILES, files per chunk
    max_review_chunks: int = 8  # env: IDO_MAX_REVIEW_CHUNKS
    # changed lines sent to the AI in one chunked review; the rest (lowest
    # risk first) is static analysis only and the summary lists it
    max_chunked_lines: int = 5000  # env: IDO_MAX_CHUNKED_LINES
    chunk_parallelism: int = 2  # env: IDO_CHUNK_PARALLELISM, chunks reviewed at once
    # USD one chunked review may spend. 0 = IDO_MAX_USD_PER_RUN. Never above
    # it: the per-run, day, month and installation caps still bound every call.
    chunked_max_usd_per_pr: float = 0.0  # env: IDO_CHUNKED_MAX_USD_PER_PR
    # expected completion tokens per agent call, for planning which chunks fit
    # the budget (the guard still checks every call against the full output cap)
    chunk_expected_output_tokens: int = 1200  # env: IDO_CHUNK_EXPECTED_OUTPUT_TOKENS
    # Time: the RQ job timeout of a review job, and the pipeline's own deadline
    # as a fraction of it. A chunked review starts a part only when
    # IDO_CHUNK_PART_SECONDS + IDO_CHUNK_TAIL_SECONDS (verifier, judge, post)
    # still fit before the deadline; after it, no further LLM stage starts
    # and the review is posted with the parts left listed as "time budget".
    job_timeout_seconds: int = 600  # env: IDO_JOB_TIMEOUT_SECONDS
    review_deadline_fraction: float = 0.7  # env: IDO_REVIEW_DEADLINE_FRACTION
    chunk_part_seconds: float = 120.0  # env: IDO_CHUNK_PART_SECONDS
    chunk_tail_seconds: float = 90.0  # env: IDO_CHUNK_TAIL_SECONDS
    # Run without any LLM: every review is Semgrep/CodeQL only and says so on
    # the PR. Needs no API key (useful before a key exists, or to stop spend).
    static_only: bool = False  # env: IDO_STATIC_ONLY
    llm_fallback_model: str = ""  # optional, e.g. ollama/codellama

    # Static analysis (lane static; spec TR-004). Semgrep runs by default
    # with Ido's bundled rules; a missing binary or a failed run is recorded
    # and the review continues (failure isolation). CodeQL is heavier (JVM +
    # ~1 GB bundle, 10-40 s per language), so it is opt-in.
    static_enabled: bool = True
    semgrep_enabled: bool = True
    semgrep_bin: str = "semgrep"
    semgrep_extra_configs: str = ""  # comma-separated, e.g. "p/owasp-top-ten" (needs network)
    semgrep_timeout: float = 60.0
    codeql_enabled: bool = False
    codeql_bin: str = "codeql"
    codeql_timeout: float = 300.0
    codeql_threads: int = 2
    codeql_ram_mb: int = 4096
    static_max_file_bytes: int = 512_000
    # Money and data-loss guard (APPROVAL.md P0-3, ido.moneyguard): line rules
    # for payment webhooks, double charges, float money, refunds, money
    # endpoints without auth and destructive migrations, a per-PR "money/data
    # risk" line on the summary, and a focused model pass (the "money"
    # specialist in multi, a reviewer checklist in single) on PRs that touch
    # money or schema code. Off by default.
    moneyguard_enabled: bool = False  # env: IDO_MONEYGUARD_ENABLED
    moneyguard_model_pass: bool = True  # env: IDO_MONEYGUARD_MODEL_PASS (needs the guard on)
    # wall-clock cap for the guard's line rules per review; it stops cleanly
    # and the risk line says how many files were not checked. Head files over
    # static_max_file_bytes and lines over 2 KB are never scanned.
    moneyguard_time_budget_s: float = 5.0  # env: IDO_MONEYGUARD_TIME_BUDGET_S

    # Proof-carrying findings (ido.proof, docs/proof.md). OFF by default; a
    # repository must ALSO opt in with `proof: true` in .ido.yml (read from the
    # default branch, so a PR cannot switch it on). For each high/critical
    # posted finding Ido asks the model for one failing test and runs it in a
    # locked sandbox against the PR head and, as a control, the base commit; a
    # test that fails on the head with the bug's exception and passes on the
    # base marks the finding PROVEN.
    proof_enabled: bool = False  # env: IDO_PROOF_ENABLED
    proof_sandbox: str = "jail"  # env: IDO_PROOF_SANDBOX, jail | docker
    proof_require_landlock: bool = True  # jail: refuse to run without file-system isolation
    # jail: lowest Landlock ABI accepted (6 = Linux 6.12+: signals and abstract
    # unix sockets scoped to the jail); below it proofs are skipped (fail closed)
    proof_min_landlock_abi: int = 6  # env: IDO_PROOF_MIN_LANDLOCK_ABI
    proof_disk_mb: int = 64  # env: IDO_PROOF_DISK_MB, total written to the scratch dir
    proof_max_processes: int = 16  # env: IDO_PROOF_MAX_PROCESSES, new processes/threads
    # jail: a delegated cgroup v2 directory (memory + pids in subtree_control);
    # each run gets a leaf with memory.max / pids.max. Empty = rlimits only
    proof_cgroup_parent: str = ""  # env: IDO_PROOF_CGROUP_PARENT
    # jail: run tests as this separate uid:gid (the worker must run as root,
    # e.g. the Docker image); empty = the worker's own uid
    proof_jail_uid: int | None = None  # env: IDO_PROOF_JAIL_UID
    proof_jail_gid: int | None = None  # env: IDO_PROOF_JAIL_GID
    proof_timeout_seconds: float = 60.0  # env: IDO_PROOF_TIMEOUT_SECONDS, per test run
    proof_memory_mb: int = 1024  # env: IDO_PROOF_MEMORY_MB
    proof_output_bytes: int = 8000  # runner output kept on the finding
    proof_max_attempts: int = 3  # env: IDO_PROOF_MAX_ATTEMPTS, findings proved per review
    proof_max_usd_per_review: float = 0.10  # env: IDO_PROOF_MAX_USD_PER_REVIEW, model spend
    proof_snapshot_max_mb: int = 50  # repository archive size cap
    proof_python: str = ""  # interpreter with pytest; empty = the worker's own
    proof_node: str = "node"
    proof_docker_bin: str = "docker"
    # docker backend: the OCI runtime, passed as `docker run --runtime=<value>`.
    # "" = Docker's default (runc); "runsc" = gVisor, a user-space kernel between
    # the test and the host kernel. With runsc set and missing from `docker info`
    # proofs are NOT run (fail closed, never a silent fallback to runc).
    proof_docker_runtime: str = ""  # env: IDO_PROOF_DOCKER_RUNTIME, "" | runc | runsc
    proof_docker_image_python: str = ""  # docker backend: an image with python + pytest
    proof_docker_image_node: str = ""  # docker backend: e.g. node:22-alpine
    # the image named in the POSTED "run it" command (a maintainer runs the test
    # in a throwaway container: no network, read-only repository mount)
    proof_posted_image_python: str = "ido-proof-python:3.12"  # env: IDO_PROOF_POSTED_IMAGE_PYTHON
    proof_posted_image_node: str = "node:22-alpine"  # env: IDO_PROOF_POSTED_IMAGE_NODE
    # Proofs never delay a review: the comment is posted first, then one proof
    # job per review runs on this queue, served by its own worker
    # (IDO_WORKER_QUEUES=proof; the review worker never takes it), within this
    # time budget; a proof the budget cannot fit is not run and its finding
    # stays exactly as posted.
    proof_queue: str = "proof"  # env: IDO_PROOF_QUEUE (empty also means "proof")
    proof_job_budget_seconds: float = 300.0  # env: IDO_PROOF_JOB_BUDGET_SECONDS
    # Every Ido worker (review or proof) sweeps proof jobs that cannot finish
    # any more (a killed worker's "running" row, a "queued" row no worker took)
    # when it starts and then about this often (min 60 s; RQ runs it between
    # jobs, so an idle worker sweeps at least every ~7 minutes).
    proof_sweep_seconds: int = 300  # env: IDO_PROOF_SWEEP_SECONDS
    # One sweep does bounded work: it closes at most this many rows and stops
    # after this many seconds (the rest waits for the next sweep). Only a
    # proof worker makes the GitHub edits; a review worker flips DB state only.
    proof_sweep_max_rows: int = 20  # env: IDO_PROOF_SWEEP_MAX_ROWS
    proof_sweep_max_seconds: float = 30.0  # env: IDO_PROOF_SWEEP_MAX_SECONDS

    # Ops
    admin_token: str = ""
    metrics_public: bool = False  # true: /metrics without the admin bearer token
    worker_queues: str = "review,fix"
    paused: bool = False  # IDO_PAUSED=true: global kill switch, drops new jobs

    # Versioned API /api/v1 (lane human: TR-001 + the spec's API Security section)
    api_rate_limit_per_minute: int = 120  # per API key, all requests
    api_write_rate_limit_per_minute: int = 30  # per API key, resolve/reanalyze
    api_auth_failures_per_minute: int = 20  # per client IP, bad/missing keys
    # memory (default): per process; redis: one window shared by every API replica,
    # falling back to memory (logged) while Redis is down (api/v1/ratelimit.py)
    api_rate_limit_backend: Literal["memory", "redis"] = "memory"  # IDO_API_RATE_LIMIT_BACKEND
    # header a trusted reverse proxy sets to the real client IP (e.g. "x-real-ip");
    # empty = the socket peer. Never set it without a proxy that overwrites the header.
    api_trusted_ip_header: str = ""  # env: IDO_API_TRUSTED_IP_HEADER
    api_max_body_bytes: int = 64 * 1024  # /api/v1 JSON bodies (webhooks excluded)
    # GitHub caps webhook payloads at 25 MB; anything larger is not GitHub, and the
    # body is read BEFORE its signature can be checked (red team: memory exhaustion)
    webhook_max_body_bytes: int = 25 * 1024 * 1024  # env: IDO_WEBHOOK_MAX_BODY_BYTES
    cors_origins: str = ""  # comma-separated dashboard origins, e.g. https://ido.example

    # "Sign in with GitHub" on the dashboard (src/ido/api/v1/oauth.py). Off
    # unless client id, client secret and callback URL are all set: the button
    # is hidden and the /api/v1/auth/github/* routes answer 404. Only logins
    # that already have an Ido user (`ido users create`) can sign in.
    github_oauth_client_id: str = ""  # env: IDO_GITHUB_OAUTH_CLIENT_ID
    github_oauth_client_secret: str = ""  # env: IDO_GITHUB_OAUTH_CLIENT_SECRET
    # The OAuth app's "Authorization callback URL", exactly as registered, e.g.
    # https://ido.example.com/api/v1/auth/github/callback
    github_oauth_callback_url: str = ""  # env: IDO_GITHUB_OAUTH_CALLBACK_URL
    # Where the browser returns after GitHub: a path on the API's host
    # ("/dashboard") or an absolute https URL when the dashboard is hosted
    # elsewhere. Config only; never taken from the request (no open redirect).
    github_oauth_dashboard_url: str = "/dashboard"  # env: IDO_GITHUB_OAUTH_DASHBOARD_URL
    github_oauth_session_hours: int = 8  # env: IDO_GITHUB_OAUTH_SESSION_HOURS (1-168)
    github_oauth_attempts_per_minute: int = 30  # per client IP, start + callback + exchange

    # Self-serve onboarding (src/ido/tenancy). Off by default: when on, every new
    # GitHub App installation becomes a team whose installer is its admin, and the
    # plan limits apply to it. Turning it on lets anyone who installs the App use
    # reviews (inside the Free plan), so it is the operator's decision.
    self_serve_enabled: bool = False  # env: IDO_SELF_SERVE_ENABLED
    # `ido martian run` without --dry-run makes paid model calls (Ido's reviewers
    # and Martian's judge): off by default, see docs/benchmark-martian.md
    martian_bench_enabled: bool = False  # env: IDO_MARTIAN_BENCH_ENABLED
    invite_days: int = 14  # env: IDO_INVITE_DAYS, how long a teammate invite stays open

    # Billing (src/ido/billing). TEST MODE ONLY unless IDO_BILLING_LIVE=1: live
    # keys (rzp_live_*, sk_live_*/rk_live_*) are refused and billing stays off.
    # With no keys the dashboard says "billing not configured"; reviews still run.
    billing_live: bool = False  # env: IDO_BILLING_LIVE (the founder's decision)
    razorpay_key_id: str = ""  # env: IDO_RAZORPAY_KEY_ID
    razorpay_key_secret: str = ""  # env: IDO_RAZORPAY_KEY_SECRET
    razorpay_webhook_secret: str = ""  # env: IDO_RAZORPAY_WEBHOOK_SECRET
    razorpay_plan_id_team: str = ""  # env: IDO_RAZORPAY_PLAN_ID_TEAM (plan_..., per seat)
    stripe_secret_key: str = ""  # env: IDO_STRIPE_SECRET_KEY
    stripe_webhook_secret: str = ""  # env: IDO_STRIPE_WEBHOOK_SECRET
    stripe_price_id_team: str = ""  # env: IDO_STRIPE_PRICE_ID_TEAM (price_..., per seat)
    # Where the provider's hosted checkout returns the browser. Config only.
    billing_return_url: str = ""  # env: IDO_BILLING_RETURN_URL, e.g. https://ido.example/#/team
    billing_grace_days: int = 7  # env: IDO_BILLING_GRACE_DAYS, past_due keeps the plan this long
    billing_max_seats: int = 500  # env: IDO_BILLING_MAX_SEATS

    # Teaching mode (src/ido/teaching): the dashboard's public https address, used
    # for the concept links in teaching comments (<url>/#/concepts/<id>) when a
    # repository sets no concepts_link_base. Empty: falls back to an absolute
    # IDO_GITHUB_OAUTH_DASHBOARD_URL, else comments carry no link.
    dashboard_public_url: str = ""  # env: IDO_DASHBOARD_PUBLIC_URL

    @field_validator("proof_docker_runtime")
    @classmethod
    def _proof_docker_runtime_known(cls, value: str) -> str:
        """Only Docker's default, runc or runsc (gVisor): any other runtime is
        refused at load, never guessed at."""
        value = value.strip()
        if value not in PROOF_DOCKER_RUNTIMES:
            raise ValueError(
                f"IDO_PROOF_DOCKER_RUNTIME must be empty, runc or runsc, not {value!r}"
            )
        return value

    @field_validator("prodfix_sandbox_timeout_seconds")
    @classmethod
    def _prodfix_sandbox_timeout_fits(cls, value: int) -> int:
        """Refuse to start when the sandbox timeout leaves the prodfix job no
        time (ido.prodfix.config.sandbox_timeout_problem)."""
        from ido.prodfix.config import sandbox_timeout_problem  # light: no db / app imports

        problem = sandbox_timeout_problem(float(value))
        if problem:
            raise ValueError(problem)
        return value

    def review_deadline_seconds(self) -> float:
        """Seconds a review pipeline may run: a fraction (0.1-0.95) of the job timeout."""
        fraction = min(0.95, max(0.1, self.review_deadline_fraction))
        return self.job_timeout_seconds * fraction

    def prodfix_replay_ttl_effective(self) -> int:
        """Replay-cache TTL actually used: max(configured TTL, signature window).

        A timestamp is accepted while |now - ts| <= max_age, so one captured
        delivery stays acceptable for up to 2 * max_age (its timestamp may be
        up to max_age in the future when first seen). The cache entry must
        outlive that whole span, whatever IDO_PRODFIX_REPLAY_TTL_SECONDS says."""
        window = 2 * max(0, int(self.prodfix_signature_max_age_seconds))
        return max(1, int(self.prodfix_replay_ttl_seconds), window)

    def min_confidence_for(self, pipeline: str) -> float:
        """The G0 confidence floor for a pipeline ("single" or "multi")."""
        if self.review_min_confidence is not None:
            return self.review_min_confidence
        calibrated = (
            self.review_prompt == "v3" if pipeline == "single" else self.multi_policy == "v2"
        )
        return 0.65 if calibrated else 0.55


@lru_cache
def get_settings() -> Settings:
    """Cached settings accessor — override in tests by clearing the cache."""
    return Settings()

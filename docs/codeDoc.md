> **SUPERSEDED (12 Nov 2026). Do not use this file as a description of Ido.**
> It is an early design note. It describes things that were never built
> (`backend/` and `dashboard/` folders, Celery, Gitleaks, OSV, tree-sitter, Prometheus/Grafana
> stacks). The code uses RQ (not Celery), Semgrep + CodeQL (no Gitleaks or OSV), and lives in
> `src/ido` and `IDO-FE`. The current, accurate descriptions are `README.md`,
> `docs/report/FINAL_REPORT.md` and `docs/VIVA_PREP.md`. Kept only for the project history.

1. Root-Level Folders
backend/ — Contains all Python backend code and configuration.

eval/ — Contains the offline AI evaluation harness, datasets, and benchmark scripts.

dashboard/ — Contains the React frontend dashboard.

infra/ — Contains Docker containers, Docker Compose configurations, proxy settings, and metrics definitions.

docs/ — Project documentation and design decision records.

tests/ — Test suites that mirror our backend folder structure.

.github/workflows/ — Automated CI/CD build pipeline configurations.
---------------------------------------------------------------------------------------

2. Backend Package Folders (inside backend/src/ido/)
Create these subfolders under backend/src/ido/:

api/ (and subfolder routers/) — HTTP API endpoints (webhooks, REST routes).
core/ — Global configuration, logging, custom error types, and metrics.
db/ (and subfolder repositories/) — Database connection, tables (models), and query functions.
queue/ — Celery background task queue logic.
github/ — GitHub API integration and authentication.
pipeline/ — Review run state machine and orchestrator.
static_analysis/ (and subfolder rules/) — Semgrep, Gitleaks, and OSV scanner adapters.
context/ — Diff patch parser, AST code parsing, secret redaction, and token budgeter.
llm/ — LiteLLM gateway client, rate limiter, price calculator, and cache.
agents/ (and subfolder prompts/) — AI agent implementations (Security, Logic, Quality, Verifier).
aggregation/ — Finding deduplication, clustering, and cross-commit fingerprinting.
publisher/ — Review comment markdown renderer and GitHub poster.
resolution/ — User finding resolution service (/ido dismiss).

--------------------------------------------------------------------------------------
3. Infrastructure & Test Folders
Under infra/, create docker/, compose/, caddy/, and prometheus/.
Under eval/, create datasets/, harness/, and reports/.
Inside Python folders, place an empty file named __init__.py (or .gitkeep for non-python empty folders). In Python, an __init__.py file tells Python that the directory should be treated as an importable module package.

--------------------

Why pyproject.toml?
In modern Python development, pyproject.toml is the single source of truth for project metadata, dependencies (FastAPI, SQLAlchemy, LiteLLM, Celery, tree-sitter, etc.), and code quality tools like ruff (linter/formatter) and mypy (type checker). 
# Ido: a verification-gated multi-agent code review platform

**Final project report.** Team G66: Anant Vardhan Pandey (product, backend, infrastructure) and
Pranjal Thange (agents, static analysis, evaluation). Track: Generative AI. Domain: DevSecOps /
developer tools. State of the code: branch `ido/integration`, 12 November 2026.

This report combines the four implementation lanes (`core`, `static`, `human`, `bench`; their own
reports are in this folder) into the structure the project specification asks for. Every claim
points at code or at test output. Where something is not built or not measured, the report says so.

---

## 1. Problem

Manual code review does not scale. Senior engineers spend hours on pull requests, and security flaws
such as SQL injection and hard-coded secrets still slip through. Small teams and individual developers
have no dedicated application-security engineer. Linters see syntax-level patterns but cannot reason
about intent, business logic or cross-file risk. Large language models can reason about intent, but on
their own they hallucinate: they report lines that do not exist and bugs that are not there, and a
reviewer who sees too many false alarms stops reading.

**Goal.** Turn a pull-request diff into a small number of structured, evidence-grounded,
explainable findings, combining deterministic static analysis (authoritative for known vulnerability
classes) with specialised LLM agents (for logic and intent), while a human reviewer keeps the merge
decision (spec ADR-005).

**Users** (spec personas): reviewers who want to review faster without missing real issues; junior
developers who want to understand *why* something is a bug; team leads who want quality without a
dedicated AppSec hire.

**Scope.** In: the 10 MVP items of the specification (table in section 13). Out (by the spec): any
autonomous merge or approval, GitLab/Bitbucket, enterprise secret scanning, IDE plugins, training a
model.

## 2. Architecture (HLD)

```mermaid
flowchart LR
    GH[GitHub PR event] -->|signed webhook| WH[Webhook receiver<br/>FastAPI]
    WH -->|job row + enqueue<br/>one transaction| Q[(Redis / RQ)]
    Q --> W[Worker]
    W --> SA[Static analysis<br/>Semgrep, CodeQL]
    W --> ORC[Multi-agent orchestrator]
    SA -->|static block| ORC
    ORC --> TRI[Triage]
    TRI --> SEC[Security agent]
    TRI --> LOG[Logic agent<br/>correctness, concurrency]
    TRI --> QUA[Quality agent<br/>performance, tests, style]
    SEC --> AGG[Aggregation<br/>G0 gate, static/LLM fusion,<br/>learnings, G2 verifier, judge]
    LOG --> AGG
    QUA --> AGG
    SA --> AGG
    AGG -->|review + inline comments| GHAPI[GitHub API]
    AGG --> DB[(PostgreSQL)]
    HUM[Human reviewer] -->|resolve / dismiss + reason| API[REST /api/v1 + RBAC]
    API --> DB
    DASH[Dashboard] --> API
    W --> MON[Logs, /metrics]
```

| Component | Responsibility | Code |
|---|---|---|
| Webhook receiver | verify HMAC, dedupe deliveries, enqueue jobs, register installations | `src/ido/api/routers/webhooks.py`, `src/ido/installations/` |
| Queue | decouple ingestion from processing; queues `review` and `fix` | `src/ido/queue/` |
| Worker / job runner | fetch PR, run the pipeline, retry or fail fast, record usage | `src/ido/review/jobs.py` |
| Static analysis | Semgrep and CodeQL on the changed files, normalised, placed on the diff | `src/ido/static_analysis/` |
| Context builder | diff parsing, budgets, untrusted wrapping, related files, optional MCP | `src/ido/review/diffmodel.py`, `context.py`, `src/ido/mcp/` |
| Orchestrator and agents | triage, specialists in parallel, model routing per agent | `src/ido/review/multi.py`, `triage.py`, `specialists.py`, `src/ido/llm/` |
| Aggregation layer | G0 gate, deduplication, static/LLM fusion, learnings, G2 verifier, judge, comment budget | `src/ido/verify/`, `src/ido/static_analysis/fusion.py`, `src/ido/review/judge.py` |
| Poster | one GitHub review with sanitised inline comments, re-anchoring if the head moved | `src/ido/review/poster.py`, `src/ido/github/` |
| Human resolution | resolve/dismiss/false-positive/reopen with reasons, from API, dashboard or PR comments | `src/ido/resolution/` |
| REST API and dashboard | `/api/v1` with API keys and roles; React dashboard | `src/ido/api/v1/`, `IDO-FE/` |
| Monitoring | `/healthz`, `/readyz`, Prometheus `/metrics`, JSON logs with request and job ids | `src/ido/api/metrics.py`, `routers/health.py`, `routers/ops.py` |

### End-to-end data flow

1. GitHub sends a signed `pull_request` event. The receiver verifies the HMAC over the raw body,
   records the delivery id, creates the job and enqueues it in one transaction, and answers 202.
2. The worker fetches the PR and its changed files, scans the title and description for prompt
   injection, and builds the context (diff budget, skipped lockfiles, untrusted wrapping).
3. Semgrep (and CodeQL when enabled) runs on the changed files at the head commit. Results touching
   a changed line become authoritative static findings and are given to the agents as evidence.
4. If the diff is over the spec's limit (1,000 changed lines or 20 files), or the deployment is
   static-only, the agents are skipped and the review is static analysis only, with a note.
5. Triage picks specialists; they run in parallel on their routed models and return strict JSON.
6. G0 checks every candidate against the diff; fusion merges agent findings into matching static
   findings; learnings suppress repeats of rejected or dismissed claims; the verifier tries to
   refute each survivor; the judge ranks and summarises; code enforces the comment budget.
7. Findings, gate checks, static findings and the review are stored; the review is posted inline.
8. A reviewer resolves or dismisses findings with a reason (PR comment, dashboard or API). Each
   decision and every pipeline step is an append-only audit event.

```mermaid
sequenceDiagram
    participant GH as GitHub
    participant WH as Webhook receiver
    participant Q as Redis queue
    participant W as Worker
    participant SA as Static analysis
    participant ORC as Orchestrator
    participant LLM as LLM agents
    participant DB as PostgreSQL
    GH->>WH: pull_request opened (signed)
    WH->>DB: delivery + job row
    WH->>Q: enqueue (same transaction)
    WH-->>GH: 202
    Q->>W: job
    W->>GH: PR + changed files
    W->>SA: Semgrep / CodeQL on changed files
    SA-->>W: static findings
    W->>ORC: diff + context + static findings
    ORC->>LLM: triage, then specialists in parallel
    LLM-->>ORC: structured findings
    ORC->>ORC: G0, fusion, learnings
    ORC->>LLM: verifier, judge
    ORC->>DB: review, findings, gate checks, audit
    W->>GH: review with inline comments
```

**Reliability.** Timeouts on every static tool and LLM call; retries with backoff for transient
LLM and GitHub errors; idempotent processing per delivery and per head commit; job status tracking
(`queued`, `running`, `succeeded`, `failed`, `dead`); configuration errors are dead at once; graceful
degradation (section 5.6).

**Scalability.** Modular services, not microservices (spec HLD). The worker pool scales separately
from the API; Postgres holds state; Redis holds only the queue.

## 3. Database design

PostgreSQL 16, SQLAlchemy 2.1 models, Alembic migrations in one linear chain:
`0001 -> 0002 -> 0003 -> 0004 -> 0005 -> core_0001 -> static_0001 -> human_0001`
(the integrator chained the three lane migrations, which were written in parallel against `0005`).
`alembic upgrade head`, `downgrade base`, `upgrade head` and `alembic check` (no drift) all pass on
Postgres 16.

| Table | Purpose | Key columns |
|---|---|---|
| `installations` | GitHub App installations | `installation_id`, account, `last_event_at` (webhook confirmed active) |
| `repositories` | repositories under an installation | `github_repo_id`, `full_name`, `is_active` |
| `pull_requests` | tracked PRs | `repository_id + number` (unique), `head_sha`, title |
| `deliveries` | webhook delivery ids (idempotency) | delivery GUID |
| `review_jobs` | one review run | status, attempts, trigger, commit, timings, usage and cost |
| `reviews` | the result of a job | summary, `models` (pipeline, models, prompt versions, routing, static tool versions, budget, degraded), status, comment id |
| `findings` | every candidate finding (the spec's agent and aggregated findings) | external key `F-XXXXX`, category, severity, file, lines, title, explanation, `evidence` (quotes, verifier verdict, provenance, merged_into), suggested fix, confidence, gate status and reason, comment id |
| `gate_checks` | one row per check per finding | check name, pass/warn/fail, detail |
| `static_findings` | every placed Semgrep/CodeQL result (the spec's `static_findings`) | tool, tool version, rule id, CWE, severity, file, lines, evidence, `in_diff`, link to the posted finding |
| `resolutions` | human decisions, append-only (the spec's `resolutions`) | finding, resolution, previous status, reason, resolved_by, via |
| `finding_states` | current human status per finding | status, last resolution |
| `users`, `api_keys` | dashboard/API access (RBAC) | role, repository allowlist; key prefix + SHA-256 hash, scopes, expiry, revocation |
| `audit_events` | append-only audit (the spec's `audit_events`) | actor, action, entity, job id, payload, time |
| `learnings` | remembered false positives per repository | file, line bucket, fingerprint, source (verifier/human) |
| `llm_spend` | one row per LLM call, for caps and cost per review | job, installation, role, model, tokens, cost, latency |
| `eval_runs`, `eval_case_results` | tiny-harness evaluation results | metrics, config hash |
| `fix_requests` | the one-click fix flow | patch, preview, status |

```mermaid
erDiagram
    INSTALLATION ||--o{ REPOSITORY : has
    REPOSITORY ||--o{ PULL_REQUEST : contains
    PULL_REQUEST ||--o{ REVIEW_JOB : triggers
    REVIEW_JOB ||--o| REVIEW : produces
    REVIEW ||--o{ FINDING : contains
    FINDING ||--o{ GATE_CHECK : checked_by
    PULL_REQUEST ||--o{ STATIC_FINDING : produces
    STATIC_FINDING }o--o| FINDING : posted_as
    FINDING ||--o{ RESOLUTION : has
    FINDING ||--o| FINDING_STATE : current
    REVIEW_JOB ||--o{ LLM_SPEND : costs
    REVIEW_JOB ||--o{ AUDIT_EVENT : records
    REPOSITORY ||--o{ LEARNING : remembers
    USER ||--o{ API_KEY : owns
```

**Mapping to the spec's data design.** The spec's `agent_findings` and `aggregated_findings` are one
`findings` table here: every candidate is stored with its gate status, and an agent finding that was
merged carries `evidence.merged_into` pointing at the surviving finding (the spec's
`merged_finding_ids`, inverted). The spec's `audit_events.pull_request_id + timestamp` index is
`(entity_type, entity_id, occurred_at)`. The spec's `users.role` uses the spec's three roles.

**Immutability (TR-009).** Postgres triggers refuse `UPDATE` and `DELETE` on `audit_events` and
`resolutions` (checked: `UPDATE audit_events` fails with "table audit_events is append-only").

## 4. API

Base URL `/api/v1` (TR-001). Every endpoint of the specification exists, with the spec's error format
and status codes; `docs/api.md` is the full map and `/docs` serves the OpenAPI document.

| Spec endpoint | Ido |
|---|---|
| `POST /repositories/install-callback` | yes (scope admin); `installation` webhooks also register repositories |
| `GET /repositories` | yes, with installation status |
| `GET /pull-requests`, `GET /pull-requests/:id` | yes, with search, filters and the spec's product states |
| `POST /webhooks/github` | yes (also `/api/webhooks/github`) |
| `GET /pull-requests/:id/findings` | yes, aggregated, with provenance and gate checks |
| `GET /pull-requests/:id/agent-findings` | yes, raw per agent |
| `POST /pull-requests/:id/reanalyze` | yes (409 while a review is running) |
| `POST /findings/:id/resolve` | yes, `{"resolution", "reason"}`, reason mandatory |

Added: `/me`, finding search and history, PR audit trail, `/audit-events`, `/stats/summary` (alias `/metrics/summary`),
`/stats/benchmark` (alias `/metrics/benchmark`), `/jobs/:id`; operator endpoints `/metrics`, `/api/admin/spend`, admin review
triggers; the public `/api/eval/bench/latest`.

**Security of the API (spec "API Security").** Authentication by API key (SHA-256 at rest, shown
once); authorisation by role (VIEWER, REVIEWER, REPO_ADMIN) and per-user repository allowlists (404
outside them); input validation (pydantic); rate limits per key and per failing IP; body-size limits;
CORS allowlist; security headers. Dashboard login by GitHub OAuth is not built (section 12).

## 5. The agents (GenAI layer)

### 5.1 Why GenAI, and why several agents
Static analysis is right for known patterns and dataflow; it cannot judge intent or business logic.
LLMs can, but must not be the authority for known vulnerability classes (spec "Why GenAI?"). Ido
therefore splits the review: static tools are authoritative where they apply; specialised agents add
reasoning and explanations. Specialists beat one general prompt on focus (a security checklist for
security), cost (cheap models for cheap jobs, specialists skipped by triage) and explainability
(each finding names its agent and model). The single-agent pipeline is kept as the A/B baseline.

### 5.2 Agents and model routing (TR-005)
| Spec agent | Ido specialists | Default model (one env var each) | Reasoning effort |
|---|---|---|---|
| Security | security | `anthropic/claude-sonnet-5-5` | medium |
| Logic | correctness, concurrency | `anthropic/claude-haiku-5-5` | low |
| Quality | performance, tests, style | `anthropic/claude-haiku-5-5` | low |
| (triage) | picks the specialists | Haiku 5.5 | low |
| (verifier) | refutes findings | Sonnet 5.5 | medium |
| (judge) | ranks, summarises | Haiku 5.5 | low |

The spec names Claude 3.5 Sonnet and Haiku through LiteLLM. Those models are retired; the defaults are
their successors, still through LiteLLM (`litellm==1.108.7`), so any provider is one variable away.

### 5.3 Prompts and structured output
Prompts are versioned markdown files (`src/ido/llm/prompts/`, `PROMPT_VERSION` line; the version is
stored on every review). They follow the spec's prompt structure: a specialised role; use only the
supplied diff, file context and static evidence; never invent lines or code; separate what the diff
shows from assumptions; flag uncertainty with a calibrated confidence; no merge decisions. Since this
integration (prompt v2), the reviewer and specialist prompts also explain the Semgrep/CodeQL block:
do not repeat a static result as a new finding, add your explanation on the same lines so it is
merged, do not take a static result on faith, and do not treat silence as safety. Output is strict
JSON validated by pydantic (the spec's structured output: finding, category, file, line range,
explanation, suggested fix, confidence, evidence references); a broken answer gets one repair re-ask,
then an empty result marked `degraded`.

### 5.4 Guardrails against hallucination (the verification gate)
| Layer | Check | Code |
|---|---|---|
| Prompt | untrusted-data wrapping, no invented lines | `review/context.py`, prompts |
| Schema | enums, ranges, `line_end >= line_start`, confidence 0..1 | `llm/schema.py` |
| G0 | file in the diff; lines inside a changed hunk; every evidence quote present in the changed hunks ("hallucinated evidence" otherwise); confidence floor 0.55; nitpick suppression; duplicate claims | `verify/gate.py`, `verify/evidence.py` |
| Fusion | static findings authoritative; provenance set only by code | `static_analysis/fusion.py` |
| Learnings | claims the verifier rejected or a human dismissed are not re-posted | `verify/learnings.py` |
| G2 | a second model attacks each finding: CONFIRMED / PLAUSIBLE / UNCERTAIN / REJECTED | `verify/verifier.py` |
| G3 | built-in regex signals recorded as corroborating evidence (never a verdict) | `verify/static.py` |
| Judge + budget | ranking, summary; code enforces at most 8 inline comments | `review/judge.py` |
| Human | resolve / dismiss with a reason | `resolution/` |

### 5.5 Prompt injection (spec "AI Safety")
PR titles, descriptions, code and file names are wrapped as untrusted data; a pattern scanner flags
instruction-like text in the PR description (audited, noted in the summary); agents report an
`injection_flag`; agents have no tools, no network and no shell; comments are sanitised before posting
(no HTML, images, links, mentions or runnable `/ido` commands).

### 5.6 Graceful degradation
| Condition | Behaviour | PR note |
|---|---|---|
| Diff over 1,000 changed lines or 20 files (lockfiles and vendored files not counted) | agents skipped, static findings posted | "over the full-review limit ... static analysis only" |
| A cost cap reached | no further LLM stage | names the cap |
| LLM unavailable after retries and the fallback model (spec TEST-010) | completed stages kept, static findings posted | "the language model was unavailable" (the internal error goes only to the audit) |
| One specialist's model down | the other agents' review is posted | "Partial AI review" |
| `IDO_STATIC_ONLY=true` | no LLM at all, no key needed | "Static-analysis-only mode" |
| Semgrep/CodeQL fails or times out | the LLM review continues | "STATIC_ANALYSIS_FAILED" in the audit and summary |

### 5.7 MCP (spec "Agent tooling: MCP")
An MCP server on the official Python SDK (`mcp==2.3.0`) exposes five read-only tools:
`get_pr_diff`, `get_file_at_ref`, `find_related_files`, `get_static_findings`, `get_repo_learnings`.
With `IDO_CONTEXT_VIA_MCP=true`, the worker starts it per review as a child process scoped to one
repository and gathers the agents' context through it; it also runs standalone for MCP clients such
as Claude Code. Honest scope: the orchestrator calls the tools; agents do not run a tool loop. It is
off by default and has its own benchmark configuration (`multi-mcp`).

### 5.8 Cost control (spec "LLM Cost/Rate-Limit Constraint")
Enforced caps (`src/ido/llm/budget.py`): $0.50 and 250k tokens per review, $2 per day, $15 per month,
$1 per installation per day (all configurable). Each call is pre-checked against the worst case
(estimated prompt tokens plus the full output budget) and recorded in `llm_spend`; prices come from
LiteLLM's price map, then overrides, then a deliberately high fallback for unknown models. The cost
formula is the spec's: Σ over agents of (input tokens × input rate + output tokens × output rate).

## 6. Static analysis

| | Semgrep | CodeQL |
|---|---|---|
| Version | 1.180.0 (pinned; in the Docker image and CI) | 2.27.3 bundle (pinned; mounted, opt-in) |
| Default | on | off (`IDO_CODEQL_ENABLED=true`) |
| Languages | Python, JavaScript/TypeScript, Java, Go, plus secrets in any file | Python, JavaScript/TypeScript |
| Rules | Ido's 35 curated rules with CWE and OWASP metadata (`static_analysis/rules/*.yml`); registry packs optional | `security-extended` suite |
| Evidence | rule, matched lines | rule, lines, and the dataflow path (source to sink) |
| Time on the fixtures | 2 to 4 s per PR | 13 s (Python), 28 s (JavaScript) per language |

Covered classes: SQL injection (CWE-89), OS command injection (CWE-78), path traversal (CWE-22),
XSS (CWE-79), code injection / eval (CWE-95), unsafe deserialisation (CWE-502), SSRF (CWE-918),
disabled TLS verification (CWE-295), debug mode, and hard-coded credentials (AWS, GitHub, Slack,
Stripe, LLM keys, Google, private keys, password and API-key literals; CWE-798).

**Placement.** A result is reportable inline only if it touches a changed line (or, for CodeQL, a
dataflow step touches one). Results elsewhere in touched files are stored and counted, never posted.

**Fusion (spec "Deterministic Reconciliation Formula").** (1) cluster by file and line range ±2;
(2) a static result and an agent finding of the same vulnerability class (same CWE family, or same
category with a similar claim) become one comment; (3) the static tool's severity and rule id stay
the primary reference, and the agent's narrative and fix are appended. The comment shows every
source: "Found by Semgrep (`ido.python.sql-injection.string-built-query`, CWE-89) + CodeQL
(`py/sql-injection`, CWE-89) + Security agent". Static findings skip the confidence floor, the
verifier and the judge (they are authoritative), but still pass the anchor checks.

**Safety.** No code from the PR is executed; tools run with a clean environment, a whole-process-group
timeout, and refuse `../`, absolute and `.git/` paths; secret values are never stored or echoed.

## 7. Human review and audit

Spec US-006/US-007, BR-007/BR-008, TR-008/TR-009. Statuses: OPEN -> RESOLVED / DISMISSED /
FALSE_POSITIVE; any closed status -> REOPENED. A reason (3 to 1,000 characters) is mandatory for every
action. Channels: `POST /api/v1/findings/{id}/resolve`, the dashboard's resolve dialog, or a PR
comment `/ido dismiss F-XXXXX <reason>` (GitHub write/maintain/admin access required; the PR author
alone cannot silence a finding on their own PR; bot comments ignored). Each decision writes one
`resolutions` row and one audit event in the same transaction; dismissals and false positives become
learnings. The dashboard shows every finding's decision history and the PR's full audit trail.

## 8. Evaluation

### 8.1 Method
- **Dataset** `eval/datasets/bench_v1`: 45 pull-request cases written by the team (original code with
  full base and head files), 37 planted bugs (security 17, logic 14, quality 6) and 9 clean PRs, in
  Python, TypeScript, JavaScript and Go; split into tuning (21 cases) and held-out (24). Ground-truth
  lines are checked to lie inside the diff.
- **Runner** `ido eval run` replays each case through the real pipeline code (fake GitHub transport,
  isolated SQLite) per configuration: `static` (the pipeline in static-only mode: Semgrep with Ido's
  rules), `signals` (the old built-in regexes, as a floor), `single`, `multi`, `multi-mcp` (the LLM
  pipelines, with the worker's per-agent model routing), and `pragent` (PR-Agent 0.49 `/review`, the
  external baseline). "Posted" is what the pipeline decided to post after the judge, fusion,
  learnings and the comment budget (the `review_planned` audit event).
- **Matching**: a posted comment is a true positive if it is in the bug's file within ±2 lines; one
  comment can claim one bug; a comment 3 or more lines away is both a miss and a false positive.
- **Metrics** (spec BRD section 9): precision = TP / posted comments; recall = TP / known bugs;
  F1; false-positive rate = share of clean PRs that received any comment (the spec gives the 15%
  target but no formula, so this definition is stated, and the false-discovery rate, 1 - precision,
  is reported next to it); line grounding = share of posted comments inside a changed hunk; evidence
  grounding = share whose quotes occur verbatim in the diff; p50/p95 latency; tokens and USD per
  review. Every metric is reported per split, per spec area and per agent.
- **Honesty rules**: the fake provider (`--llm fake`) never sees the ground truth and only checks the
  plumbing; its reports are marked FAKE and never reach `latest.json` or the dashboard. A real run is
  capped by `--max-usd`.

### 8.2 Results measured so far (no LLM)

Run on 12 Nov 2026 on the build server (4 cores, aarch64), all 45 cases, report
`eval/results/bench/20261112-232844-bench_v1-all-measured.json` (also in `latest.json` and on the
dashboard's Benchmark page):

| Configuration | Posted | TP | FP | Precision | Recall | F1 (≥ 0.75) | FPR clean PRs (≤ 15%) | Line grounding (≥ 98%) | p50 / p95 latency |
|---|---|---|---|---|---|---|---|---|---|
| `static` (Semgrep 1.180.0, Ido's 35 rules, through the pipeline) | 7 | 7 | 0 | 100% | 18.9% (7/37) | 0.32 (not met) | 0% (met) | 100% (met) | 3.8 s / 3.9 s |
| `signals` (built-in regexes) | 4 | 4 | 0 | 100% | 10.8% (4/37) | 0.20 (not met) | 0% (met) | 100% (met) | < 1 ms |

By area, `static` catches 7 of the 17 security bugs (41%), none of the 14 logic bugs and none of
the 6 quality bugs; held-out recall 21%, tuning 17%. Caught: SQL injection (two cases), a hard-coded
cloud key, unsafe pickle deserialisation, shell injection, `innerHTML` XSS and an unsafe YAML loader.

**Reading.** This is the expected shape and the reason for the project: static analysis is precise
(no false positives, including on the parameterised-query bait case, after the integration fixed the
regex false positive the bench lane had reported) but it only sees known patterns. 30 of the 37 bugs,
including every logic and quality bug, need reasoning about intent: that is what the LLM agents must
add without losing the precision. The F1 target cannot be met by static analysis alone. Latency is
Semgrep's start-up and scan time per PR, well inside the spec's 30-second static SLA.

The fake-provider pass (all 45 cases, all six configurations, 0 errors) only proves the plumbing; its
numbers are not results and are not reported here.

### 8.3 Results with LLMs (measured 13 Nov 2026)

One real pass over all 45 cases on 13 Nov 2026 (`ido eval run --config static,single,multi --llm real
--split all`), routing as in 5.2 (Sonnet 5.5 for security and the verifier, Haiku 5.5 for the rest).
Report: `eval/results/bench/20261113-181056-bench_v1-all-measured.md` (per case, per agent, chart);
the dashboard's Benchmark page reads `latest.json`. Total spend for the pass: about $0.89.

| Configuration | Precision | Recall | F1 (>= 0.75) | FPR clean PRs (<= 15%) | Line grounding (>= 98%) | p50 / p95 latency | Cost / PR |
|---|---|---|---|---|---|---|---|
| static (Semgrep) | 100% | 19% | 0.32 (not met) | 0% (met) | 100% (met) | 4.2 s / 8.2 s | $0 |
| single (one reviewer) | 100% | 97% | 0.99 (met) | 0% (met) | 100% (met) | 8.5 s / 11.1 s | $0.0087 |
| multi (triage, specialists, verifier, judge) | 90% | 100% | 0.95 (met) | 0% (met) | 100% (met) | 16.5 s / 22.2 s | $0.0110 |

Held-out split (24 cases, never used to write prompts): single F1 1.00, multi F1 0.95, static F1 0.35.
Recall by area for multi: security 17/17, logic 14/14, quality 6/6.

What this shows, honestly:
- The LLM layer is what makes the targets reachable: static analysis alone stays at F1 0.32.
- Both LLM pipelines meet every BRD target (F1, false-positive rate, grounding, latency well under
  the 60 s webhook-to-comment bound, cost far under the $0.50 cap).
- On this small dataset the **single reviewer scored higher F1 than the multi-agent pipeline**
  (0.99 vs 0.95). Multi found every bug (recall 100%) but posted 4 extra comments that were not
  labelled bugs (the correctness specialist 2, the tests specialist 1, Semgrep 1), so its
  precision is 90%. The cases are small (one or two bugs each); multi's advantage, depth on larger
  and mixed PRs, is not exercised by this dataset. This is a limitation of the dataset, stated here
  rather than tuned away.
- One pass only: the spread over repeated runs, `multi-mcp` and the PR-Agent baseline with a real
  model are not yet measured on bench_v1 (commands in `docs/report/bench.md`); PR-Agent and
  repeated runs are measured on real-world PRs in 8.5.

### 8.4 SLA
The spec's SLAs (static P95 < 30 s for diffs under 500 lines; agent fan-out P95 < 15 s;
webhook-to-comment < 60 s) can only be measured on the deployed system with a real model; the audit
trail's timestamps give webhook-to-comment per job. Semgrep took 2 to 4 s per PR on the fixtures;
CodeQL 13 to 28 s per language, which is why it is opt-in.

### 8.5 Real-world evaluation (measured 13 Nov 2026)

To check the synthetic numbers against real code, we built `eval/datasets/real_v1`. It has 87
pull requests from 52 public projects (Python, JavaScript, TypeScript). 60 are reversed security
fixes taken from the GitHub Advisory Database, so each PR re-introduces the real bug; 27 are clean
merged commits. Every configuration reviewed all 87 PRs with the real model. Full analysis:
[`docs/report/real_world.md`](real_world.md). Tables and charts: `eval/results/real/`.

| Configuration | Precision | Recall | F1 | Clean PRs flagged | Cost / PR |
|---|---|---|---|---|---|
| static (Semgrep) | n/a | 0% | 0.00 | 0% | $0 |
| single, Sonnet (2 runs) | 85% / 84% | 73% / 70% | 0.79 / 0.76 | 11% | $0.0101 |
| single, Haiku (2 runs) | 83% / 90% | 73% / 73% | 0.78 / 0.81 | 11% / 4% | $0.0010 |
| multi (default routing) | 86% | 70% | 0.77 | 15% | $0.0132 |
| multi, all Haiku | 82% | 67% | 0.73 | 11% | $0.0026 |
| PR-Agent (Sonnet) | 51% | 93% | 0.66 | 70% | $0.0122 |

- Real code is harder: F1 falls from 0.95-0.99 (bench_v1) to 0.76-0.81. The single reviewer
  still meets the 0.75 target.
- PR-Agent finds more of the bugs but flags 70% of clean PRs. Ido's precision stays at 83-90%.
- Static analysis found none of the real bugs. Ido's 16 Semgrep rules match application sink
  patterns (SQL strings, `shell=True`, `eval`, unsafe YAML), and these library-internal bugs have
  no such sink.
- **Cost:** single on Haiku matches single on Sonnet within run-to-run noise at a tenth of the cost
  ($0.001 per review). We recommend it as the default; the code default was not changed. It
  missed one logic bug more on average (3-4 of 7 against 4-5 of 7).
- Limits: 87 PRs, at most two runs per configuration, file excerpts only, and "clean" means no
  known bug. Total spend: about $5.10.

## 9. Security

Summarised from `docs/security.md` (threat model T1 to T8 plus the November controls).

| Area | Control |
|---|---|
| Webhooks | HMAC-SHA256 over the raw body, constant-time compare, fail closed, delivery dedupe, 25 MB body cap at the edge |
| Access | API keys hashed at rest, three roles, repository allowlists (404 outside), rate limits, body caps, CORS allowlist, security headers |
| Human decisions | scope checks (403), GitHub permission checks for PR commands, mandatory reasons, append-only records |
| AI safety | untrusted wrapping, injection scanner, no agent tools, schema validation, evidence checks, sanitised comments, model and prompt versions per review |
| Static tools | no execution of PR code, clean environment, timeouts, path checks, secrets never echoed |
| Secrets | only in an env file and a key file outside the repository (mode 600, container uid 10001); never in git, images or command lines |
| Deployment | TLS by Caddy; Postgres and Redis not published; API bound to 127.0.0.1; `/metrics` not public |
| Cost abuse | enforced caps; unknown prices charged high; global pause and static-only switches |

Fix flow: patches are validated with `git apply --check` and a syntax check, previewed, and applied
only after `/ido approve` by an authorised user, to a new branch with a separate PR; Ido never pushes
to the PR's branch.

## 10. Testing

| Spec test level | What exists |
|---|---|
| Unit | diff model, gate, evidence check, schema, LLM client (LiteLLM mock responses: retries, backoff, repair, fallback, costs), router, budget, sanitiser, injection scanner, static normalisers, fusion, metrics |
| Integration | full pipeline (single and multi) with a scripted LLM and a fake GitHub; Semgrep and CodeQL on fixture repositories; budget stops; LLM outage; oversized diffs; learnings; MCP over a real stdio child process; fix flow; benchmark runner |
| API | `/api/v1` (auth, scopes, 404 isolation, pagination, errors, resolve), webhooks (signatures, dedupe, installation events), metrics |
| UI | dashboard tests with Vitest + Testing Library (sign-in, states, provenance, resolve dialog, viewer restrictions, benchmark) |
| End-to-end | offline demo (single and multi), Docker Compose smoke test of the production stack |
| Security | HMAC, injection, sanitising, RBAC, audit immutability, tool path checks |
| AI/ML evaluation | bench_v1 runner (section 8) and the tiny smoke harness |
| Performance | latency recorded per benchmark case and per LLM call; not load-tested |

The spec's sample test cases: TEST-001/002 (`tests/integration/test_webhook_api.py`, `tests/unit/test_webhook_signature.py`), TEST-003/004/006
(`tests/integration/test_static_tools.py`), TEST-005 (malformed JSON: `tests/unit/test_llm.py`),
TEST-007/008 (`tests/integration/test_api_v1.py`), TEST-009 (delivery dedupe, `test_webhook_api.py`), TEST-010
(`tests/integration/test_degrade_gaps.py`).

Results on the integration branch (12 Nov 2026): `pytest` 438 passed, 0 skipped, 0 failed, with Semgrep 1.180.0, CodeQL 2.27.3 and the PR-Agent 0.49 virtualenv installed (without them the Semgrep, CodeQL and PR-Agent tests skip); `ruff check`, `ruff format --check`
and `mypy` (strict) clean; dashboard Vitest 14 passed and `tsc -b && vite build` clean; Alembic
upgrade/downgrade/upgrade and `alembic check` clean on Postgres 16; the production compose stack
smoke-tested (`docs/DEPLOY.md` section 8). CI runs the Python gates with Semgrep and the dashboard's
tests and build on every push and pull request.

## 11. Deployment and operations

One VM with Docker Compose: `migrate` (Alembic, one-shot), `api`, `worker` (queues `review,fix`),
Postgres 16, Redis 7 and `web` (Caddy 2.10 with automatic HTTPS, serving the dashboard and proxying
the API). Images are tagged by commit for rollback; `pg_dump` backups; JSON logs with rotation;
`/metrics` for Prometheus. Runbook, including the GitHub App's permissions and where the secrets
live: `docs/DEPLOY.md`. Status: smoke-tested on the build server, then run live as the GitHub App
`ido-review-g66`, which reviewed 87 real PRs on a public repository on 13-14 Nov 2026
(`docs/report/head_to_head.md`).

## 12. Limitations

- **Real-model numbers exist but have limits** (section 8; `real_world.md`, `real_world_v2.md`,
  `improvements.md`): the best configuration still misses about 1 bug in 11 and flags about 1 clean
  PR in 9 on held-out real PRs; real-world labels were narrowed by an AI agent, not a human. The
  offline demo's answers are canned.
- **One live run only**: 87 PRs on one public repository, opened by the team (13-14 Nov,
  `head_to_head.md`); no paying users yet.
- **Dataset**: 45 small cases written by the team; one bug is about 2.7 points of recall; real PRs
  are harder, and the authors' knowledge of the bugs may bias the prompts (hence the held-out split).
- **CodeQL**: Python and JS/TS only, changed files only (no dataflow through unchanged files), opt-in.
- **MCP**: orchestrator-driven; agents do not call tools autonomously.
- **Dashboard login**: API keys, not GitHub OAuth; rate limits per API process.
- **No RAG** (optional in the spec), no check runs, no container/image scan in CI.
- **Deviation from ADR-001**: PR-Agent is the external baseline, not the git-integration base.

## 13. Built vs specification

| MVP item | Status |
|---|---|
| 1 GitHub App + webhook | built; ran live (87 PRs, 13-14 Nov) |
| 2 Diff parsing and context | built |
| 3 Semgrep + CodeQL | built (CodeQL opt-in) |
| 4 Multi-agent review | built (default); measured with real models (section 8.3) |
| 5 Aggregation and dedup | built |
| 6 Evidence-grounded inline comments | built; posted live on 87 real PRs |
| 7 Human resolve workflow | built |
| 8 Audit trail | built, append-only |
| 9 Dashboard | built (API-key login) |
| 10 Benchmark | built; measured with real models (bench_v1, real_v1, real_v2) |

TR-001 to TR-010: all built (README table). Architecture decision records and deviations:

| ADR (spec) | Decision taken | Why |
|---|---|---|
| ADR-001 build on PR-Agent | not the base; used as the external baseline | dependency conflicts (pydantic, LiteLLM, Starlette, FastAPI pins) and a global settings object; Ido's own client already covered webhooks, file fetches and backoff |
| ADR-002 Python + FastAPI | as specified | |
| ADR-003 Semgrep + CodeQL authoritative | as specified; CodeQL opt-in | CodeQL's database build per commit (13 to 28 s per language) threatens the 30 s static SLA |
| ADR-004 multi-agent layer | as specified, plus a verifier and a judge; single agent kept as the baseline | precision-first: every finding must survive refutation |
| ADR-005 human in the loop | as specified; Ido never approves or merges | |
| (new) LiteLLM with Claude 5.5 models | spec's Claude 3.5 models are retired | same routing idea, current models |
| (new) API keys before OAuth | OAuth needs a registered OAuth app and more time | RBAC and allowlists work the same |

## 14. Future work

1. Run the real benchmark (three passes, held-out headline) and decide single vs multi on the numbers.
2. Deploy publicly with the GitHub App on a sample repository; measure webhook-to-comment latency.
3. A larger dataset from real open-source bug-fix PRs (the Qodo PR-Review-Bench adapter exists).
4. GitHub OAuth login for the dashboard; a shared Redis rate-limit window for several API replicas.
5. Repository style-guide retrieval (RAG) where it measurably helps; per-team rule severity.
6. CodeQL databases cached per base commit, so dataflow through unchanged files is covered within
   the SLA.
7. Agents that call the MCP tools themselves, with a bounded tool budget.
8. Container image and dependency scanning in CI; check runs on the PR.

## Appendix: lane reports

`docs/report/core.md` (LLM layer, routing, cost caps, evidence gate, operations),
`docs/report/static.md` (Semgrep, CodeQL, fusion), `docs/report/human.md` (resolution workflow,
`/api/v1`, dashboard), `docs/report/bench.md` (dataset, runner, MCP, PR-Agent baseline).

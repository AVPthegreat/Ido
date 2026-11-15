# Viva preparation

Plain-words explanations of every part of Ido, then short answers to the questions in the project
specification. Both of you must be able to explain every part, not only your own. Each answer says
where the code is, so you can open it when an examiner asks "show me".

Rule for the viva: say what is built, what is measured and what is not. "We have not run it on a real
model yet; here is the harness and the cost estimate" is a strong answer. Never claim a number that is
not in `eval/results/bench/latest.json`.

---

## Part 1: how each part works

### 1. The webhook (`src/ido/api/routers/webhooks.py`)
GitHub sends a POST for every PR event, signed with HMAC-SHA256 using a secret only GitHub and Ido
know. Ido recomputes the signature over the **raw bytes** before parsing JSON (parsing first would let
an attacker make us do work for free) and compares in constant time. No secret configured means every
webhook is refused (fail closed). The delivery id is stored in `deliveries`, so a repeated delivery
returns "duplicate". For `opened` / `synchronize` / `reopened` / `ready_for_review` it upserts the
installation, repository and PR, creates a `review_jobs` row and enqueues the job **in the same
transaction**: if Redis is down, the database change is rolled back and GitHub's redelivery works.
Draft PRs wait. `installation` events register repositories (US-001).

### 2. The queue and the worker (`src/ido/queue/`, `src/ido/review/jobs.py`)
Redis + RQ. The API only enqueues (fast, under GitHub's 10-second limit); the worker does the slow
work. Transient errors are retried (15 s, 60 s, 180 s); configuration errors (no key, no App key) go
straight to `dead` because retrying cannot help. The job's status is visible in the API and dashboard.

### 3. Diff and context (`review/diffmodel.py`, `review/context.py`)
The PR's files come from the GitHub API with their patches. Ido parses each hunk to know exactly which
new-side lines changed. Lockfiles, vendored and generated files are skipped; a budget caps files and
lines for the prompt. Everything from the PR (title, description, code) is wrapped in
`<untrusted_source>` tags: the prompts say this is data, never instructions.

### 4. Static analysis (`src/ido/static_analysis/`)
Semgrep 1.180.0 runs on the PR's changed files at the head commit with Ido's 35 rules (SQL injection,
command injection, path traversal, XSS, eval, deserialisation, SSRF, disabled TLS, hard-coded secrets;
Python, JS/TS, Java, Go), each tagged with CWE and OWASP ids. CodeQL 2.27.3 (opt-in) builds a database
for Python and JS/TS and keeps the dataflow path ("line 3 (request) -> line 10 -> line 13") as
evidence. Tools run in a clean environment (no Ido secrets), with a timeout that kills the whole
process group, and they only parse code, never run it. A result is "reportable" only if it touches a
changed line. Everything is stored in `static_findings` with the tool version.

### 5. The agents (`review/triage.py`, `review/specialists.py`, `review/agents.py`, `llm/prompts/`)
Triage (cheap model) classifies the PR and picks specialists. The six specialists are correctness,
concurrency (the spec's **logic** agent), security (the **security** agent), performance, tests, style
(the **quality** agent). They run in parallel threads. Each gets the diff, the related-file context and
the Semgrep/CodeQL block, and must return strict JSON (pydantic schema): file, lines, category,
severity, title, explanation, evidence quotes, suggested fix, confidence. A broken JSON answer gets
one repair re-ask, then an empty result (never a crash).

### 6. Model routing and the LLM client (`llm/router.py`, `llm/client.py`)
LiteLLM is the provider abstraction (the spec's Adapter pattern). Each role has its own model, set by
an env var: Sonnet 5.5 for the security agent and the verifier (deep reasoning), Haiku 5.5 for triage,
logic, quality and the judge (fast, cheap). Retries with exponential backoff on 429/5xx/timeouts, none
on auth errors, one optional fallback model.

### 7. The gate G0 (`verify/gate.py`, `verify/evidence.py`)
Deterministic checks on every candidate: the file is in the diff; the lines are inside a changed hunk
(GitHub can only anchor there); every evidence quote really appears in the changed hunks (else
"hallucinated evidence"); confidence at least 0.55; not a near-duplicate of another finding (same
file, overlapping lines, similar wording). Every check result is stored in `gate_checks`.

### 8. Static/LLM fusion (`static_analysis/fusion.py`)
The spec's Deterministic Reconciliation Formula: cluster by file and lines within ±2; if a static tool
and an agent flag the same vulnerability class (same CWE family, or same category with a similar
claim), they become **one** comment; the static tool's severity and rule id win; the agent's
explanation and fix are appended; the comment says "Found by Semgrep (rule, CWE) + Security agent".
Provenance is set only by code, so a model cannot pretend to be Semgrep.

### 9. Learnings (`verify/learnings.py`)
When the verifier rejects a finding, or a human dismisses one or marks it a false positive, Ido stores
a fingerprint (file, line bucket, normalised title). Next time a near-identical candidate appears in
that repository, it is suppressed before posting, with a visible `learnings` gate check.

**No repeats across pushes (`verify/repeats.py`).** Each push re-reviews the whole diff. A candidate
that matches a finding Ido already posted on an earlier commit of the same PR, still open (same file,
same category, a near-identical title, a shared evidence quote, within 20 lines; one candidate per
earlier finding), is not posted again and costs no verifier or judge call. When in doubt it posts:
a missed bug is worse than a repeated comment. It is stored with a `repeat_of_open` gate check, and the
PR summary lists the earlier findings that are still open. A finding someone marked resolved that
comes back is posted again (the fix did not hold).

### 10. The verifier G2 and the judge (`verify/verifier.py`, `review/judge.py`)
The verifier is a separate model call that is told to attack each finding: CONFIRMED, PLAUSIBLE
(posted with softer wording), UNCERTAIN or REJECTED (not posted). The judge ranks the survivors, writes
the summary and picks what to post; code enforces the comment budget (8 inline comments).

### 11. Posting (`review/poster.py`, `github/sanitize.py`)
One GitHub review with inline comments. Comments are sanitised (no HTML injection, no runnable
`/ido` commands echoed, length caps). Right before posting, Ido re-checks the PR head; if new commits
arrived, findings are re-anchored or dropped.

### 12. Degradation (`review/degrade.py`)
Static analysis only, with a note on the PR, when: the diff is over 1,000 lines or 20 files; a cost cap
is hit; or the LLM is down after retries (spec TEST-010). One specialist failing still posts the others'
review ("partial"). `IDO_STATIC_ONLY=true` runs without any LLM.

### 13. Cost control (`llm/budget.py`)
Before every call: estimated prompt tokens plus the full output budget times the model's price must
fit the caps (per review $0.50, per day $2, per month $15, per installation per day $1, 250k tokens
per review). Every call is written to `llm_spend`, so the day and month caps hold across workers.
Unknown model prices are charged a deliberately high rate, so a cap can never be bypassed.

### 14. Human resolution (`resolution/`)
`resolve`, `dismiss`, `false-positive`, `reopen`, each with a mandatory reason (3 to 1,000 chars),
from the API, the dashboard or a PR comment (`/ido dismiss F-XXXXX reason`). PR commands need GitHub
write/maintain/admin access; the PR author alone cannot silence a finding on their own PR. Each
decision writes a `resolutions` row and an audit event in one transaction.

### 15. Audit (`audit/service.py`, migration `human_0001`)
Every step writes an `audit_events` row (actor, action, entity, job, payload, time). Postgres triggers
refuse UPDATE and DELETE on `audit_events` and `resolutions` (immutable-style records, TR-009).

### 16. API and RBAC (`api/v1/`, `api/security.py`)
`/api/v1` is the spec's versioned API. API keys (`ido_<prefix>_<secret>`, stored as SHA-256, shown
once) belong to users with a role: VIEWER (read), REVIEWER (read + resolve), REPO_ADMIN (+ admin).
Each user can be limited to a repository allowlist; resources outside it answer 404, so ids cannot be
probed. Rate limits, body size limits, CORS allowlist and security headers.

### 17. Dashboard (`IDO-FE/`)
React + TypeScript + Tailwind. Pages: repositories (installation status), PR list (search, filter), PR
detail (findings grouped by severity or agent/tool, provenance, evidence, gate checks, resolve dialog,
history, audit, re-run), audit trail, benchmark. Every page has loading, empty and error states;
severity is shown with an icon and a word, never colour alone.

### 18. MCP (`src/ido/mcp/`, `docs/mcp.md`)
An MCP server (official SDK) that exposes Ido's context as tools: `get_pr_diff`, `get_file_at_ref`,
`find_related_files`, `get_static_findings`, `get_repo_learnings`. With `IDO_CONTEXT_VIA_MCP=true`
the worker starts it as a child process per review and gathers the agents' context through it. It
also runs standalone for Claude Code or Claude Desktop (`ido mcp serve`).

### 19. Benchmark (`src/ido/bench/`, `eval/datasets/bench_v1/`)
45 PR cases written by the team (37 bugs: 17 security, 14 logic, 6 quality; 9 clean PRs), split into
tuning (21) and held-out (24). The runner replays each case through the real pipeline per
configuration and scores posted comments: true positive = right file within ±2 lines.

---

## Part 2: the questions the examiners will most likely ask

**What is MCP and where is it used?**
The Model Context Protocol is an open standard for giving an LLM application tools and data through a
uniform client/server interface (JSON-RPC over stdio or HTTP), instead of custom glue per tool. In
Ido, `src/ido/mcp/server.py` is an MCP server with five read-only tools over the PR, the repository
files, the static findings and the learnings. The pipeline uses it as an MCP client when
`IDO_CONTEXT_VIA_MCP=true`: one child process per review, scoped to that one repository. Honest scope:
the orchestrator calls the tools on the agents' behalf; the agents do not run a free tool-calling loop.
It is off by default, and the benchmark has a `multi-mcp` configuration to measure whether it helps.

**Where is static analysis?**
`src/ido/static_analysis/`. Semgrep runs in every review (stage `run_static_stage`, called from both
pipelines before the agents); CodeQL when `IDO_CODEQL_ENABLED=true`. Rules are in
`static_analysis/rules/*.yml`. Raw results are in the `static_findings` table; posted ones carry
"Found by Semgrep (...)". Static findings are authoritative for known vulnerability classes.

**Why multi-agent instead of one LLM call?**
Three reasons. Focus: a security prompt with a security checklist finds more security bugs than one
prompt asked to find everything. Cost: triage skips specialists that are not needed (a docs-only PR
runs none) and cheap models do the cheap jobs; only security and the verifier use the bigger model.
Explainability: every finding is tagged with the agent and model that produced it. The trade-off is
more calls and more latency, so the single-agent pipeline is kept as the A/B baseline, and the
benchmark measures both. If multi does not beat single on real numbers, we will say so.

**How do you prevent hallucinated findings?**
Layers, cheapest first: (1) the prompt forbids invented lines or code; (2) strict JSON schema; (3) G0:
lines must be inside a changed hunk and every evidence quote must literally appear in the diff, else
the finding is rejected as "hallucinated evidence" (the offline demo shows one being rejected);
(4) the verifier, a second model told to refute; (5) static grounding: static findings are
authoritative and agents are asked to attach their explanation to them; (6) the human resolves or
dismisses. The benchmark measures line grounding and evidence grounding.

**How do you control cost?**
Enforced caps per review, day, month and installation, checked before every call with a worst-case
estimate, and every call recorded in `llm_spend`. Cheap models for triage, logic, quality and the
judge; triage skips specialists; the diff budget keeps prompts small; LLM results are cached per
prompt hash for eval runs; static analysis is free. When a cap is hit, the review degrades to static
analysis only and says so. `/metrics` and `/api/admin/spend` show spend against the caps. The benchmark
records cost per review and stops at `--max-usd`.

**Why is human review still necessary?** The tool can be wrong in both directions and cannot know
business intent; the spec's ADR-005 makes Ido review-support only. Ido never approves or merges.

**What happens when static analysis fails?** The tool status is `failed`, `timeout` or
`unavailable`, the audit gets `STATIC_ANALYSIS_FAILED`, the summary says so, and the LLM review
continues.

**What happens when the LLM is down?** Retries with backoff, then the fallback model, then the review
is posted as static analysis only with a note; if only one specialist fails, the rest is posted as a
partial review. Covered by `tests/integration/test_degrade_gaps.py` (TEST-010).

**How do you avoid duplicate reviews on repeated webhook delivery?** The delivery id is unique in
`deliveries`; a replay returns 200 "duplicate". Before posting, Ido also checks whether a review for
the same head commit was already posted.

**How is agent/model version tracked per finding?** Each review stores the pipeline, every agent's
model and prompt version, the routing table and the static tool versions; static findings store their
tool version; prompts carry a `PROMPT_VERSION` line (reviewer and specialist are v2 since the static
evidence section was added).

**How is LLM output validated?** Pydantic schemas with enums and ranges (line_end >= line_start,
confidence 0..1), one repair re-ask, then an empty result; then G0, the verifier and the judge.

**How do you test the multi-agent pipeline?** A scripted fake LLM that answers each stage, so the real
pipeline code (gates, fusion, storage, audit) runs in tests without a network; integration tests for
budget stops, outages, oversized diffs, learnings, MCP context; the benchmark with real models.

**How do you secure the webhook endpoint?** HMAC over the raw body, constant-time compare, fail
closed, 25 MB body limit at Caddy, dedupe by delivery id, no secrets in responses.

**How are secrets managed?** Only environment variables from a file outside the repository (mode 600)
and a key file owned by the container user; nothing in git or in the image. Static tools run with a
clean environment.

**How would you deploy the system?** One VM, Docker Compose, Caddy for HTTPS: `docs/DEPLOY.md`.

**Why PostgreSQL over a document store?** The data is relational (repository > PR > review > finding
> gate checks / resolutions), we need joins and aggregates for metrics, transactions for
"enqueue with the job row", and triggers for the append-only audit.

**Why separate the worker from the API?** Different runtime profiles: the API must answer GitHub in
under 10 seconds; reviews take tens of seconds and call slow tools. They scale independently.

**How are APIs versioned?** The path: `/api/v1`. A breaking change would get `/api/v2` alongside.

**Why not build on PR-Agent, as ADR-001 says?** We tried to plan it in: PR-Agent 0.49 pins pydantic,
LiteLLM, Starlette and FastAPI versions that conflict with ours, and it runs on a global settings
object. Our own GitHub client already does what we needed from it. So we used PR-Agent where it adds
the most evidence: as the external baseline on the same benchmark cases (`src/ido/bench/pragent.py`).

**Why both Semgrep and CodeQL?** Semgrep is fast pattern matching (seconds) and covers four languages
with our rules; CodeQL does real dataflow (source to sink across functions) but needs a database build
(13 to 28 seconds per language here), so it is opt-in.

### Scenario questions

1. *An agent flags a line that does not exist in the diff.* G0 `anchor_in_hunk` fails, the finding
   is stored as rejected with the reason, and it is never posted. It counts against line grounding in
   the benchmark.
2. *Semgrep and the security agent disagree on severity.* Static wins (the spec's authority rule); the
   agent's narrative is appended to the single comment.
3. *A PR description contains a prompt injection.* It is wrapped as untrusted data; the injection
   scanner flags it, the summary notes it, and the agents are told to set `injection_flag`. Tests in
   `tests/unit/test_injection.py`.
4. *The LLM becomes unavailable mid-review.* Completed stages are kept; the rest degrades to static
   analysis only, or to a partial review if only one specialist failed; the PR note says which.
5. *The false-positive rate spikes after a model update.* Compare benchmark runs before and after
   (`ido eval-compare`), per agent and per area; the prompt and model versions are on every review;
   roll back by changing the role's env var.
6. *Review latency increases sharply.* `/metrics`: LLM latency by role and model, queue depth, static
   run time in the audit payload; check provider latency, queue backlog, CodeQL being on.
7. *A user tries to resolve a finding on a repository they cannot access.* The API answers 404
   (outside the user's allowlist), a VIEWER key gets 403, a PR commenter without write access gets a
   polite refusal; every attempt is audited. TEST-008 is covered in `tests/integration/test_api_v1.py`.
8. *The same commit triggers two deliveries.* Delivery-id dedupe, and the "already posted for this
   head commit" check.
9. *A team dismisses 70% of security findings.* Either the security agent is noisy for that code base
   (tune the confidence floor, check the verifier) or the team is ignoring real issues; the dismissal
   rate per category is on the metrics summary; read the reasons.
10. *The business wants auto-merge for low-risk PRs.* Not before: measured precision far above the
    target on real PRs, a policy that defines "low risk", required human approval kept for anything
    security-related, and a rollback plan. The spec keeps this out of scope.

### Architecture questions

1. *Single LLM call for everything?* See "Why multi-agent" above.
2. *Multiple LLM providers?* LiteLLM: change the model string per role; the price map and caps
   follow.
3. *RAG for style guides?* Index the repository's CONTRIBUTING and style docs (chunk, embed, store
   per repository), retrieve the top passages for the changed files, add them as an untrusted block.
   Not built: the spec marks RAG optional.
4. *Scale to many repositories?* More workers (the queue is shared), separate queues per tier, a
   per-SHA static cache, Postgres read replicas for the dashboard.
5. *Disaster recovery?* Daily `pg_dump`, Redis AOF, images tagged by commit, infrastructure as one
   compose file; the queue can be rebuilt from `review_jobs`.
6. *Data isolation across installed repositories?* Every query is scoped by repository; API users have
   repository allowlists and get 404 outside them; the MCP server refuses any other repository.
7. *Roll back a bad prompt or model?* Prompts are versioned files; models are env vars per role;
   redeploy the previous commit or change the variable; the benchmark confirms.
8. *Detect quality drift?* Re-run the benchmark on every prompt or model change; watch the dismissal
   rate and confidence distribution on `/metrics`.
9. *Audit every finding end to end?* Webhook delivery -> job -> every pipeline step -> each gate
   check -> posting -> each human decision, all keyed by job id and finding key.
10. *Reduce LLM cost at scale?* Cheaper models where the benchmark allows, caching, skipping
    specialists via triage, smaller context, static-only for huge diffs.

### Beginner definitions (one line each)

Code review: another engineer reads a change before it is merged. Static analysis: checking code
without running it. LLM: a language model trained to predict text. Prompt: the instructions and data
sent to it. Inference: running the model to get an answer. RAG: retrieving relevant documents and
adding them to the prompt. Webhook: an HTTP call a service makes to you when something happens. API: a
defined way for programs to talk. PostgreSQL: a relational database. Audit log: an append-only record
of who did what and when. Multi-agent system: several specialised model calls that cooperate.
Human-in-the-loop: a person makes the final decision. RBAC: permissions by role. CI/CD: automatic
tests and deployment on every change. Observability: logs, metrics and traces to see what the system
does. Model versioning: recording exactly which model and prompt produced each output. Public sample
repositories: no proprietary code leaves its owner, which the spec requires for a student demo.

### Numbers to know

- Tests: pytest 438 passed (with Semgrep, CodeQL and PR-Agent installed), dashboard vitest 14.
- 35 Semgrep rules; Semgrep 1.180.0; CodeQL 2.27.3; LiteLLM 1.108.7; MCP SDK 2.3.0.
- Dataset: 45 cases, 37 bugs, 9 clean PRs; matching window ±2 lines.
- Measured (no LLM): Semgrep through the pipeline: precision 100%, recall 18.9% (7 of 37, all
  security; 0 of 14 logic, 0 of 6 quality), F1 0.32, 0 false positives on the 9 clean PRs, 3.8 s per
  PR. This is why the agents exist: 30 of the 37 bugs need reasoning, not patterns.
- Targets: F1 >= 0.75, FPR <= 15%, line grounding >= 98%, webhook-to-comment < 60 s.
- Caps: $0.50 per review, $2 per day, $15 per month.
- Limits: 1,000 changed lines or 20 files before static-only.

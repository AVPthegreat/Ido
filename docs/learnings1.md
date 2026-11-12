> **SUPERSEDED (12 Nov 2026). Do not use this file as a description of Ido.**
> It is an early design note. It describes things that were never built
> (`backend/` and `dashboard/` folders, Celery, Gitleaks, OSV, tree-sitter, Prometheus/Grafana
> stacks). The code uses RQ (not Celery), Semgrep + CodeQL (no Gitleaks or OSV), and lives in
> `src/ido` and `IDO-FE`. The current, accurate descriptions are `README.md`,
> `docs/report/FINAL_REPORT.md` and `docs/VIVA_PREP.md`. Kept only for the project history.

# Ido — Engineering Concepts: Lifetime Learning Reference

> This document is a personal, living reference. Every concept here was learned while building Ido — an autonomous multi-agent code review platform. Each entry includes a real-world analogy, a plain-language explanation, and exactly how it applies inside Ido.

---

## Table of Contents

1. [Celery & Task Queues](#1-celery--task-queues)
2. [Orchestrator & State Machines](#2-orchestrator--state-machines)
3. [Static Analysis Tools — Semgrep, Gitleaks, OSV](#3-static-analysis-tools--semgrep-gitleaks-osv)
4. [LiteLLM — Universal AI Gateway](#4-litellm--universal-ai-gateway)
5. [Resolution Service](#5-resolution-service)
6. [Prometheus & Caddy — Observability & Proxy](#6-prometheus--caddy--observability--proxy)

---

## 1. Celery & Task Queues

### The Core Idea
A **task queue** separates fast, short-lived work (accepting an incoming request) from slow, heavy work (running code analysis, calling AI models). The web server handles the fast part and hands off the slow part to background workers.

### Real-World Analogy
> Imagine a busy restaurant. When a customer orders food, the **waiter** does not stand at the kitchen stove for 20 minutes watching the food cook. The waiter writes an **order ticket**, pins it on the **kitchen queue board**, and immediately walks back to greet new customers. Meanwhile, the **line cooks** (background workers) pull tickets off the board and cook the meals independently.

**In this analogy:**
- **Waiter** = FastAPI web server
- **Order ticket** = Celery task
- **Kitchen queue board** = Redis (the message broker)
- **Line cooks** = Celery worker processes running in the background

### In Ido
When GitHub sends a webhook notification (`"A Pull Request was opened!"`), our FastAPI server must respond in **under 500 milliseconds** or GitHub will think we are offline. But running Semgrep, Gitleaks, and 4 AI agents takes **1–2 minutes**.

So our server:
1. Immediately replies `202 Accepted` to GitHub ✅
2. Drops a **Celery task** into **Redis** (the queue board)
3. A background **Celery worker** picks up the task and runs the full analysis pipeline independently

**Key Settings in Ido:**
| Setting | Value | Why |
|---|---|---|
| `acks_late = True` | Tasks only acknowledged after completion | Prevents lost tasks if a worker crashes mid-analysis |
| `visibility_timeout` | 600 seconds | Worker has 10 min before Redis re-queues the task |
| Queues | `q.io`, `q.analysis` | Separates GitHub API calls from CPU-heavy scanning |

---

## 2. Orchestrator & State Machines

### The Core Idea
A **state machine** is a model where a process moves through a fixed sequence of named states, one at a time, with clearly defined transitions between them. An **orchestrator** is the component that drives this sequence — it decides what happens next and handles failures at each stage.

### Real-World Analogy
> Think of a **movie director** on set. The director does not pick up the camera, act in the scene, and edit the footage all at once. Instead, they call out commands in sequence: *"Action! Cut! Next scene!"* — coordinating each specialist (cinematographer, actor, editor) in the right order.

### In Ido
The **Orchestrator** manages each PR review run through a strict sequence of states, persisted in the database so that if a worker crashes, the run can resume from where it left off.

```
QUEUED
  │
  ▼
FETCHING          ← Download diff & code tarball from GitHub
  │
  ▼
STATIC_ANALYSIS   ← Run Semgrep, Gitleaks, and OSV scanners
  │
  ▼
CONTEXT_BUILD     ← Parse diff, extract code symbols, redact secrets
  │
  ▼
AGENT_REVIEW      ← Run Security, Logic, and Quality agents in parallel
  │
  ▼
VERIFYING         ← Adversarial Verifier agent filters false positives
  │
  ▼
AGGREGATING       ← Merge duplicate findings across agents into clusters
  │
  ▼
COMMENTS_POSTED   ← Post final inline review comments to GitHub PR ✅
  │
  (on any failure)
  ▼
ANALYSIS_FAILED   ← Mark run as failed; log reason; alert
```

If any stage fails with a **TransientError** (e.g., GitHub rate limit), the orchestrator retries. If it is a **PermanentError** (e.g., invalid tarball), it immediately marks the run as `ANALYSIS_FAILED`.

---

## 3. Static Analysis Tools — Semgrep, Gitleaks, OSV

### The Core Idea
**Static analysis** means examining source code *without running it*, to find bugs, security vulnerabilities, or dangerous patterns. These tools are **deterministic** — given the same code, they always produce the same findings. No AI guesswork, no hallucinations.

### Why Use Static Analysis Alongside AI?
AI agents are powerful at understanding intent and context but can occasionally hallucinate findings. Static analysis tools are exact and authoritative. **Ido's rule**: if Semgrep flags a SQL injection, that is a confirmed finding — the AI cannot override it. AI agents then *add context and explanation* around static findings.

---

### Tool 1 — Semgrep

| Property | Detail |
|---|---|
| **What it scans** | Source code logic and structure |
| **How it works** | Pattern-matching against a ruleset library of known vulnerability signatures |
| **What it catches** | SQL Injection, Cross-Site Scripting (XSS), Path Traversal, Insecure Deserialization, Command Injection |
| **Speed** | Very fast — runs in seconds |
| **In Ido** | Runs against only the **changed lines** of the PR diff. Findings on unchanged lines are discarded. |

> **Example**: Semgrep sees `query = "SELECT * FROM users WHERE id = " + user_input` and immediately flags it as a SQL injection vulnerability.

---

### Tool 2 — Gitleaks

| Property | Detail |
|---|---|
| **What it scans** | The text of code changes (the diff patch) |
| **How it works** | Regex pattern matching for known secret formats |
| **What it catches** | Hardcoded API keys, passwords, AWS access keys, GitHub tokens, private keys |
| **Critical role in Ido** | Runs **before** any code is sent to the LLM — detected secrets are replaced with `[REDACTED:<type>]` in the prompt |

> **Example**: A developer accidentally commits `api_key = "sk-ant-api03-..."` in a config file. Gitleaks catches it immediately and Ido posts an urgent `CRITICAL` severity comment before it ever reaches Claude.

---

### Tool 3 — OSV (Open Source Vulnerabilities)

| Property | Detail |
|---|---|
| **What it scans** | Dependency manifest files (`requirements.txt`, `package.json`, `pyproject.toml`) |
| **How it works** | Queries the [OSV.dev](https://osv.dev) public database of known CVEs |
| **What it catches** | Third-party libraries with known security flaws (e.g., a version of `requests` with a known vulnerability) |
| **In Ido** | Only runs when a PR modifies a manifest file |

> **CVE** = Common Vulnerabilities and Exposures. A publicly catalogued, numbered security flaw in a specific version of a software package.

---

## 4. LiteLLM — Universal AI Gateway

### The Core Idea
Different AI providers (Anthropic, OpenAI, Google, local models via Ollama) each have completely different Python APIs, authentication methods, and response formats. **LiteLLM** is a unified wrapper that presents one consistent interface for all of them.

### Real-World Analogy
> Think of LiteLLM as a **universal power adapter plug**. Your laptop charger has one shape, but when you travel to Europe, the wall socket is different. A universal adapter plugs into any socket and delivers power to your laptop without you changing anything about the laptop itself.

### In Ido
All four AI agents (Security, Logic, Quality, Verifier) call AI models through **one LiteLLM client**. We write the agent logic once — if we decide to switch from Claude Sonnet to GPT-4o, we change one line in the settings file, not four agent files.

**LiteLLM also handles automatically:**

| Feature | What it does |
|---|---|
| **Automatic retries** | On `429 Rate Limit` or `5xx` server errors, retries with exponential backoff |
| **Cost calculation** | Tracks exact USD cost of every LLM call (tokens × price table) |
| **Prompt caching** | Marks shared system prompts with Anthropic cache headers — saves ~90% cost on repeated prefix tokens |
| **Structured output** | Forces the AI to respond in a valid JSON schema (Pydantic models) — prevents free-form hallucinated text |

**Model routing in Ido:**
| Agent | Model | Why |
|---|---|---|
| Security, Logic, Verifier | Claude Sonnet 5 | High accuracy, complex reasoning |
| Quality, Triage, Summarizer | Claude Haiku 4.5 | Faster, cheaper, sufficient for simpler tasks |

---

## 5. Resolution Service

### The Core Idea
After Ido posts code review findings on a GitHub PR, the story does not end there. Developers need to be able to **respond** to those findings — dismissing false positives, confirming fixes, or suppressing repeated noise. The Resolution Service handles all of this interaction.

### In Ido
The Resolution Service is the bridge between what happens **on GitHub** and what is recorded in **Ido's database**. It listens for two types of events:

**1. Slash command in a PR comment:**
```
/ido dismiss False positive — this variable is sanitized upstream
```
The service:
- Validates the user has `write` permission on the repository
- Marks the finding cluster as `DISMISSED` in the database
- Records a **suppression rule** so future runs on the same PR never re-post this finding

**2. GitHub "Resolve conversation" button click:**
- GitHub sends a webhook event when a conversation thread is marked resolved
- The service detects the HTML metadata marker (`<!-- ido:run=... cluster=... fp=... -->`) embedded in the original comment
- It syncs the resolution state into the database

**Audit Log:**
Every resolution action writes an append-only record to the `audit_events` table:

| Field | Example |
|---|---|
| `actor` | `pranjal` |
| `action` | `DISMISSED` |
| `reason` | `"False positive — sanitized upstream"` |
| `channel` | `SLASH_COMMAND` or `GITHUB_RESOLVE` |
| `timestamp` | `2026-09-25T18:24:45Z` |

This audit log is **append-only** — records are never deleted. This creates a permanent, tamper-evident trail of every decision made on every finding.

---

## 6. Prometheus & Caddy — Observability & Proxy

---

### Caddy — Web Server & Reverse Proxy

### The Core Idea
A **reverse proxy** sits between the public internet and your internal application servers. It is the gatekeeper — all incoming traffic passes through it before reaching your application.

### Real-World Analogy
> Think of Caddy as the **security guard and receptionist** at the front desk of an office building. Visitors from the public street do not wander directly to any desk they like. The receptionist verifies who they are, points them to the right room, and stops anyone suspicious at the door.

### In Ido

| Feature | What Caddy does |
|---|---|
| **HTTPS/TLS** | Automatically fetches and renews SSL certificates (via Let's Encrypt). All traffic is encrypted — no manual certificate management needed. |
| **Request routing** | Routes `ido.yourdomain.com/api/*` → FastAPI on port `:8000`, and `ido.yourdomain.com/` → React dashboard on port `:80` |
| **Rate limiting** | Blocks abusive bots or attackers from flooding the webhook receiver |
| **Security headers** | Adds HTTP security headers (`Strict-Transport-Security`, `X-Frame-Options`, etc.) automatically |

---

### Prometheus — Metrics & Monitoring System

### The Core Idea
**Prometheus** is a system that continuously collects numerical measurements ("metrics") from your running application and stores them as time-series data. It answers questions like: *"How has our error rate changed over the last 6 hours?"*

### Real-World Analogy
> Think of Prometheus as the **flight instruments dashboard** in an aircraft cockpit. A pilot doesn't guess whether the plane is flying at the right altitude or speed — they continuously read real gauges. If altitude drops dangerously, an alarm sounds immediately.

### In Ido

**Metrics Ido tracks:**

| Metric Name | What it measures |
|---|---|
| `ido_runs_total` | Total review runs by status (`COMMENTS_POSTED`, `ANALYSIS_FAILED`, etc.) |
| `ido_stage_duration_seconds` | Time spent in each pipeline stage (FETCHING, AGENT_REVIEW, etc.) |
| `ido_llm_latency_seconds` | How long each AI agent call takes, by model |
| `ido_cost_usd_total` | Total cumulative money spent on LLM API calls |
| `ido_llm_tokens_total` | Token consumption broken down by model and direction (input/output/cache) |
| `ido_findings_total` | Findings by source tool and final disposition (posted, suppressed, dismissed) |
| `ido_queue_depth` | Number of tasks waiting in each Celery queue right now |

**Alerts Prometheus triggers:**
- Error rate > 10% of runs → **PagerDuty / email alert**
- Daily LLM spend > 80% of `IDO_MAX_USD_PER_INSTALLATION_DAY` → **Budget warning**
- Queue depth > 50 tasks → **Scaling alert**

Prometheus data is visualized in **Grafana** dashboards — interactive charts showing all metrics over time.

---

*Last updated: Session 0 — Foundations*
*Built while learning: Pranjal Thange*
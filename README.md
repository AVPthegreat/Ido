# Ido

**Reviews the logic, not just the syntax.**

A multi-agent code reviewer that pairs static analysis with specialized LLM agents to catch security, logic, and quality issues linters miss — and explain why.

---

## The Problem

Manual code review does not scale. Senior engineers spend hours reviewing pull requests, and security flaws — SQL injection, hardcoded secrets, insecure dependencies — routinely slip through. Small teams can't afford a dedicated AppSec engineer, and existing linters catch syntax-level issues but can't reason about intent, business logic, or cross-file risk the way a human reviewer can.

## What Ido Does

Ido triggers automatically on GitHub pull requests and runs a two-layer review:

1. **Deterministic static analysis** — Semgrep and CodeQL scan the diff for known vulnerability patterns and cross-file dataflow risks.
2. **Specialized LLM reasoning agents** — separate agents for **security**, **logic bugs**, and **code quality** interpret the static findings alongside the diff and surrounding file context, then produce explainable, context-aware comments posted directly on the PR.

Ido is built on top of [PR-Agent](https://github.com/qodo-ai/pr-agent), the open-source engine behind Qodo, for git integration and diff handling. Our contribution is what sits on top of it: **the multi-agent orchestration and finding-aggregation layer** — a capability that's publicly known to exist but kept closed-source in commercial tools like Qodo Merge.

## Why This, Not Another Wrapper

The AI code review space is crowded — CodeRabbit, Greptile, Qodo Merge are all shipping in 2026. We're not trying to out-build funded teams. We're targeting a specific, real gap: the self-hosted, open-source version of PR-Agent explicitly does *not* include multi-agent architecture or a context engine — those are paywalled. Ido builds that layer openly.

We're also not going to claim "best-in-class accuracy" without backing it up — benchmark claims across this category are notoriously inconsistent and often vendor-reported. Ido is evaluated against a curated set of real-world PRs with known, documented bugs, with catch rate, false-positive rate, and latency reported transparently.

## Architecture

```
GitHub PR opened/updated
        │
        ▼
  Webhook Receiver ──► validates signature, extracts diff
        │
        ▼
   Redis Task Queue ──► decouples ingestion from processing
        │
        ▼
      Worker
        │
        ├──► Static Analysis (Semgrep, CodeQL)
        │
        ├──► Security Agent  ─┐
        ├──► Logic Agent      ├──► parallel LLM reasoning
        └──► Quality Agent   ─┘
        │
        ▼
  Aggregation Layer ──► dedupes & reconciles findings across agents
        │
        ▼
   GitHub API ──► posts inline PR comments
```

This pipeline mirrors a queue → worker → dispatcher → result-aggregation pattern already validated in production on a separate project (an online judge submission pipeline), adapted here to a static-analysis domain instead of code execution.

## Tech Stack

| Layer | Tools |
|---|---|
| Language | Python |
| Queue / Infra | Redis, Docker |
| Static Analysis | Semgrep, CodeQL |
| LLM Layer | Claude API, LiteLLM |
| Git Integration | PR-Agent (open-source base), GitHub API |
| Backend | FastAPI |
| Agent Tooling | MCP (Model Context Protocol) |

## Features

**Must-have (v1)**
- GitHub webhook trigger on PR open/update
- Diff parsing and context extraction
- Static analysis integration (Semgrep, CodeQL)
- Multi-agent LLM review (security, logic, quality)
- Inline PR comments
- Cross-agent finding aggregation and deduplication

**Stretch goals**
- Review dashboard with historical trends
- Benchmark comparison view against other tools
- Configurable rule severity
- GitLab / Bitbucket support

## Evaluation

Ido is benchmarked on:
- **Bug catch rate** — against a curated real-world PR dataset with known, documented bugs
- **False positive rate**
- **Review latency**
- **F1 score** against the known-bug dataset

Results are published alongside methodology — no black-box accuracy claims.

## Roadmap

| Month | Focus |
|---|---|
| 1 | GitHub App setup, webhook + diff ingestion pipeline, static analysis integration |
| 2 | Multi-agent LLM review layer, finding aggregation/dedup logic, PR comment posting |
| 3 | Benchmark evaluation on real PR dataset, review dashboard, final report + demo |

## Who It's For

Small engineering teams and individual developers without a dedicated AppSec or senior reviewer, and student/junior developers who want explainable feedback as a learning tool — not just a pass/fail lint result.

## Team

- Anant Vardhan Pandey
- Pranjal Thange

## Acknowledgments

Built on top of [PR-Agent](https://github.com/qodo-ai/pr-agent) (Qodo, open-source).
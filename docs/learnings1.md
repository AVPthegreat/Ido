1. What is a Celery Queue? : In Ido: When GitHub sends a notification ("A Pull Request was just opened!"), our web server must answer GitHub in less than half a second (202 Accepted). Running deep code scans and AI agents takes 1 to 2 minutes. Celery + Redis acts as our ticket board and background worker system. Celery accepts the job, puts it in Redis (the queue board), and background worker processes pick it up and do the heIn Ido: When GitHub sends a notification ("A Pull Request was just opened!"), our web server must answer GitHub in less than half a second (202 Accepted). Running deep code scans and AI agents takes 1 to 2 minutes. Celery + Redis acts as our ticket board and background worker system. Celery accepts the job, puts it in Redis (the queue board), and background worker processes pick it up and do the heavy analysis without making GitHub wait.avy analysis without making GitHub wait.

----------------------------------------------
2. What is an Orchestrator?
In Ido: The Orchestrator is the step-by-step master director (a state machine) for a PR review run. It ensures every stage happens in order:

FETCHING: Download the code patch from GitHub.
STATIC_ANALYSIS: Run Semgrep and Gitleaks scanners.
CONTEXT_BUILD: Prepare the diff and code functions for the AI.
AGENT_REVIEW: Run our Security, Logic, and Quality AI agents in parallel.
VERIFYING: Run our adversarial Verifier agent to filter out false alarms.
AGGREGATING: Merge duplicate findings into clear clusters.
PUBLISHING: Post the final review comments to GitHub.
If any step fails or times out, the orchestrator safely handles the failure and makes sure Ido degrades gracefully instead of crashing.

-----------------------------------------------------

3. What is the use case of Semgrep, Gitleaks, and OSV scanners?
These are deterministic static analysis tools — automated scanners that check code for known security patterns instantly without needing AI:

=> Semgrep: Scans the source code logic for security vulnerabilities and code bugs (like SQL Injection, Cross-Site Scripting, or Path Traversal) by looking at code structure. It is fast, deterministic, and free of AI hallucinations.

=>Gitleaks: A specialized secret scanner. It checks the code patch for accidentally hardcoded credentials, passwords, API tokens, or AWS keys before we send any text to an LLM provider.

=> OSV (Open Source Vulnerabilities): A dependency scanner. It inspects manifest files (requirements.txt for Python, package.json for JavaScript) and queries an official open security database to check if any third-party library imported in the PR has a known security flaw (CVE).

-------------------------------------------------------
4. What is LiteLLM?
Analogy: Think of LiteLLM as a universal power adapter plug. Different AI companies (Anthropic Claude, OpenAI GPT-4, Google Gemini, or local models) use completely different code interfaces and API formats.
In Ido: LiteLLM gives us one unified Python interface to call any AI model. Instead of writing separate custom code for Claude, OpenAI, and local models, we write our agent code once using LiteLLM. LiteLLM also automatically handles:
    Automatic retries when API limits are hit (429 rate limit errors).
    Exact per-call cost calculation in USD.
    Anthropic Prompt Caching markers to save money.

------------------------------------------------------------
5. What is the Resolution Service?
In Ido: After Ido posts code review comments on a GitHub PR, human developers interact with those comments. The Resolution Service manages what happens next:
    If a developer replies /ido dismiss <reason> on GitHub, it validates that the user has permission to dismiss it.
    If a developer clicks "Resolve conversation" on GitHub, it syncs that state with Ido's database.
    It records a suppression rule so if the developer updates the PR, Ido remembers to never re-post a finding that was already dismissed.
    It writes an append-only audit log (audit_events) recording who resolved or dismissed the finding, when, and through which channel.

---------------------------------------------------
6. What are Prometheus and Caddy?
Caddy: A modern web server and reverse proxy.
What it does: Caddy sits at the outer edge of our system facing the internet. It automatically handles HTTPS/SSL encryption certificates, routes web requests safely to our FastAPI application (:8000), and rate-limits incoming traffic so malicious bots cannot flood our server.
Prometheus: A real-time metrics and monitoring system.
What it does: Prometheus acts as the digital health monitor for Ido. It continuously collects operational numbers ("metrics"), such as:
How many review runs succeeded vs failed?
How much money have we spent on LLM tokens today?
How long did each stage take in seconds?
How many tasks are waiting in the Celery queue?
If the error rate spikes or daily spend reaches 80% of our budget limit, Prometheus triggers alert notifications.

-----------------------------------------------------------------
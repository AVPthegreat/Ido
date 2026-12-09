# Ido demo video script (5 to 7 minutes)

> For the 12 Dec demo day (90-second live part: proven bug, money guard, clean PR, production
> fix) use [DEMO_DAY_RUNBOOK.md](DEMO_DAY_RUNBOOK.md) and `uv run ido demo-day`. This script is the
> longer walkthrough video.

Two speakers: **A** (Anant: product, backend, deployment) and **P** (Pranjal: agents, static analysis,
evaluation). Swap freely, but each of you should present the part you own.

The demo uses a **public sample repository** with one pull request that plants three bugs: a SQL
injection and a hard-coded API key (which Semgrep catches) and an off-by-one (which only an LLM agent
can catch). That split is the whole point of the project, so the video shows it on purpose.

## 0. Before recording (setup checklist, about 30 minutes, once)

1. Ido is deployed (see `docs/DEPLOY.md`) with `IDO_LLM_API_KEY` set, the GitHub App installed on the
   sample repository, and the cost caps at their defaults.
2. Create the public repository `ido-demo-shop` with one file on `main`:

   `shop/orders.py` on `main`:
   ```python
   import os
   import sqlite3

   PAYMENT_API_KEY = os.environ["PAYMENT_API_KEY"]


   def get_conn():
       return sqlite3.connect("shop.db")


   def find_orders(customer_id):
       conn = get_conn()
       return conn.execute(
           "SELECT id, total FROM orders WHERE customer_id = ?", (customer_id,)
       ).fetchall()
   ```

3. Create the branch `feature/order-history` that replaces the file with the buggy version below,
   push it, but **do not open the PR yet** (you open it on camera):

   ```python
   import sqlite3

   PAYMENT_API_KEY = "pk_demo_4f9a1c7e2b8d6f3a0e5c9b7d1a2f4e6c"


   def get_conn():
       return sqlite3.connect("shop.db")


   def find_orders(customer_id):
       conn = get_conn()
       query = f"SELECT id, total FROM orders WHERE customer_id = '{customer_id}'"
       return conn.execute(query).fetchall()


   def last_n_totals(totals, n):
       # returns the last n order totals, newest first
       result = []
       for i in range(len(totals) - n, len(totals) + 1):
           result.append(totals[i])
       return list(reversed(result))
   ```

   The three planted bugs: line 3 (hard-coded key, CWE-798), line 12 (SQL injection, CWE-89),
   line 19 (`len(totals) + 1` reads past the end: IndexError). The key is a fake demo string.
   We checked Ido's Semgrep rules on this exact file: they report lines 3 and 12, not line 19.

4. Do one full rehearsal on a second branch the day before, so the model's answers are known. If
   the off-by-one is not found in the rehearsal, say so in the video; do not edit it out.
5. Have three browser tabs ready: the GitHub repository, the dashboard (signed in with a
   REVIEWER key), and the Architecture diagram from `README.md`. Terminal ready with
   `uv run ido demo --pipeline multi` as the offline fallback.
6. Screen at 1920x1080, browser zoom 125%, notifications off.

## 1. The problem (0:00 to 0:40), speaker A

Show: the README title.

Say: "Code review does not scale. Small teams have no security reviewer, and linters only see syntax:
they flag patterns, they cannot reason about intent. Ido is a GitHub App that reviews every pull
request with two layers: deterministic static analysis, Semgrep and CodeQL, and specialised LLM agents
for security, logic and quality. It posts only what it can ground in the diff, and a human stays in
charge of every merge. Ido never approves or merges anything."

## 2. Architecture (0:40 to 1:30), speaker P

Show: the Mermaid diagram from the README.

Say, pointing along the diagram: "A signed webhook reaches FastAPI. We check the HMAC signature on the
raw body before parsing anything, store the delivery id so a repeated delivery is ignored, and enqueue
a job in Redis in the same database transaction. A worker fetches the changed files. Semgrep runs
first; its results go to the agents as evidence. A triage agent picks which specialists run, and they
run in parallel, each on its own model: Sonnet for security, Haiku for logic and quality, through
LiteLLM. Then the gate: every finding must sit inside a changed hunk, every quote it gives must really
be in the diff, and a second model, the verifier, tries to refute it. Static findings are authoritative:
when an agent and Semgrep flag the same line, they become one comment with Semgrep's rule id and the
agent's explanation. Everything is stored in Postgres with an append-only audit trail."

## 3. Live: open the PR (1:30 to 2:15), speaker A

Do: on GitHub, open a PR from `feature/order-history` to `main`, title "Add order history helpers".
Then open the App's **Advanced > Recent Deliveries** page.

Say: "Opening the PR sends a `pull_request` webhook. Here is the delivery: 202 Accepted, so the job is
queued. The receiver answered in milliseconds; the review runs in the background."

Show: the dashboard's Pull requests page: the PR appears with its status moving from Queued to
Comments posted (refresh once).

## 4. The review on the PR (2:15 to 3:30), speaker P

Show: the PR's "Files changed" tab with the inline comments, then the summary comment.

Say:
- On line 12: "SQL injection. Note the line: *Found by Semgrep, rule ido.python.sql-injection, CWE-89,
  plus Security agent*. Semgrep owns the classification and severity; the agent adds the explanation,
  the concrete input that breaks it, and the fix. One comment, not two."
- On line 3: "The hard-coded key, found by Semgrep's secrets rule. Ido's static finding never stores or
  echoes the matched secret value."
- On line 19: "The off-by-one. No static rule can see this: `range` runs to `len(totals) + 1`, so the
  loop reads one past the end. This one comes from the logic agent, with the quoted line as evidence
  and a confidence score."
- On the summary: "The summary counts findings by severity, says which tools and models ran, and says
  how many candidates were rejected and not posted."

If the off-by-one was not found: "The logic agent did not find the off-by-one this time. That is why we
measure recall on a benchmark instead of trusting one demo."

## 5. Precision first: what was rejected (3:30 to 4:15), speaker P

Show: the dashboard PR detail page, tick "Show findings the gate rejected".

Say: "Here are the findings Ido did not post, each with the reason: below the confidence threshold,
rejected by the verifier, or merged into a static finding. If an agent quotes code that is not in the
diff, the evidence check rejects it as a hallucination. Grouping by agent or tool shows which agent
produced what, with the model and the prompt version."

## 6. Human in the loop (4:15 to 5:15), speaker A

Do: on the PR, comment `/ido dismiss F-XXXXX demo key, rotated and moved to the vault in the next PR`
on the hard-coded key finding (copy the F- id from its comment).

Say: "Reviewers stay in control. Only users with write access can resolve or dismiss, and a reason is
mandatory. The PR author alone cannot silence a finding on their own PR."

Show: Ido's reply on the PR, then the dashboard: the finding is now Dismissed, its decision history
shows who, when, why and through which channel, and the Audit page shows the `finding_dismissed` event.

Say: "The audit trail is append-only: the database itself refuses updates and deletes. And the
dismissal becomes a learning: if the same claim comes back on the next push, Ido does not post it
again." (Optional, if time allows: push a one-line change and show that the dismissed finding is not
re-posted.)

## 7. Benchmark (5:15 to 6:15), speaker P

Show: the dashboard Benchmark page.

Say: "We built a labelled dataset of 45 pull requests: 37 planted bugs across security, logic and
quality, and 9 clean PRs to measure false positives, split into tuning and held-out sets. The
benchmark replays every case through the real pipeline in several configurations: static analysis
only, a single agent, the multi-agent pipeline, and PR-Agent as an external baseline. A comment counts
only if it lands within two lines of the real bug." Then read the real numbers from the page, against
the targets: F1 at least 0.75, false-positive rate at most 15%, line grounding at least 98%. Say
plainly which targets are met and which are not. Mention cost per review and latency from the same
table.

## 8. Limits and next steps (6:15 to 6:50), speaker A

Say: "What Ido does not do yet: CodeQL is opt-in and covers Python and JavaScript only, because it is
slow; the dataset is small and written by us; dashboard login uses API keys rather than GitHub OAuth.
Next: a larger real-world dataset, repository style guides through retrieval, and per-team rule
severity. Ido is a review-support tool: the merge decision stays with a human."

## Fallbacks during recording

| Problem | What to do |
|---|---|
| The webhook does not arrive | App page > Recent Deliveries > Redeliver; check `docker compose logs web api` |
| The LLM is down or the cost cap is hit | Keep recording: the PR still gets the Semgrep findings and a note that says "static analysis only". Explain it: this is the spec's graceful degradation (TEST-010) |
| No network at all | `uv run ido demo --pipeline multi` in the terminal. Say that the model answers are canned and everything after them (gates, fusion, storage, audit) is real |

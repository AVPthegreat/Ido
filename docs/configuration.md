# Per-repository settings: `.ido.yml`

Put a `.ido.yml` file at the root of a repository to change how Ido reviews it. Every key is
optional; a missing file means the defaults below.

Ido reads the file from the repository's **default branch** (through the GitHub contents API) at
the start of every review. A pull request therefore cannot change the rules of its own review:
edit `.ido.yml` on the default branch and the next review uses it.

```yaml
# .ido.yml
enabled: true                 # false: Ido skips this repository entirely
include: ["src/**"]           # review only these paths (globs); empty = everything
exclude: ["src/generated/**", "**/*.min.js"]
severity_threshold: medium    # post only medium and above (critical, high, medium, low)
max_inline_comments: 5        # 0-20 inline comments per review (default 8)
skip_categories: [style, tests]
incremental: true             # on a push, review only the hunks changed since the last review
rereview_max_per_hour: 4      # at most 4 AI reviews of one PR per hour (may only tighten the server limit)
rereview_max_usd_per_pr: 0.50 # at most $0.50 of AI spend per PR (may only tighten the server limit)
repo_context: false           # do not send code from outside the diff (definitions, callers) to the model
chunked_review: false         # big PRs: static analysis only instead of a review in parts
max_review_chunks: 4          # big PRs: at most 4 parts get the AI review (may only tighten the server limit)
mode: teaching                # tutor, not fixer, for student pull requests (docs/teaching.md)
proof: true                   # prove high/critical findings with a failing test (docs/proof.md)
```

| Key | Default | What it does |
|---|---|---|
| `enabled` | `true` | `false` stops every review of the repository (audited as `repo_disabled`). |
| `include` | `[]` (all) | Path globs to review. Files outside them are not sent to the agents. |
| `exclude` | `[]` | Path globs never reviewed (on top of lockfiles and vendored files, which are always skipped). |
| `severity_threshold` | `low` | Findings below this severity are stored but not posted. |
| `max_inline_comments` | server setting (8) | Inline comment budget per review, 0 to 20. |
| `skip_categories` | `[]` | Finding categories this team does not want: `correctness`, `security`, `concurrency`, `performance`, `contract`, `tests`, `style`. |
| `incremental` | server setting (`true`) | `false`: every push gets a full review of the whole PR diff. |
| `rereview_max_per_hour` | server setting (6) | 1-60. AI reviews of one PR per rolling hour. Can only lower the server limit. |
| `rereview_max_usd_per_pr` | server setting ($1.00) | Up to 1000. AI spend on one PR, in USD. Can only lower the server limit. |
| `repo_context` | server setting (`false`) | `false`: the agents see only the diff and the surrounding window, no code from other files. Can only turn the server setting off, never on. |
| `chunked_review` | server setting (`true`) | `false`: a PR over the full-review limit gets static analysis only instead of a [review in parts](#big-pull-requests-chunked-review). Can only turn the server setting off. |
| `max_review_chunks` | server setting (8) | 1-50. Parts of a big PR that get the AI review. Can only lower the server limit. |
| `proof` | `false` | `true`: this repository opts in to [proof-carrying findings](proof.md): Ido writes a test for each high/critical finding and runs it in a sandbox against the PR head. Needs the server switch `IDO_PROOF_ENABLED=true` as well. |
| `mode` | `review` | `teaching`: comments explain why, name and link a concept, give a hint instead of the fix (no code blocks); `/ido fix` needs a listed instructor (by GitHub account id). With `level`, `concepts_link_base`, `reveal_fix_after`, `instructors`, `batch`, `batches`. The organisation's `.github/.ido.yml` wins when it says `mode: teaching`. See [teaching.md](teaching.md). |

## `skip_categories`

- A finding in a turned-off category, from an agent or from Semgrep/CodeQL, is **stored but not
  posted**. It keeps a visible `repo_category_off` gate check, so the dashboard shows why.
- In the multi-agent pipeline the specialist of a turned-off category (`security`, `correctness`,
  `concurrency`, `performance`, `tests`, `style`) is **not run at all**, so it costs nothing.
- The review summary on the pull request says which categories are off, so nobody mistakes
  "no style comments" for "no style problems".
- Turning `security` off is allowed (some teams run a separate security scanner) but removes Ido's
  strongest category; think twice.

## Big pull requests (chunked review)

A PR over the full-review limit (`IDO_FULL_REVIEW_MAX_LINES` 1,000 changed lines or
`IDO_FULL_REVIEW_MAX_FILES` 20 files; lockfiles and vendored files not counted) used to get static
analysis only. With the multi-agent pipeline (the default) it is now **reviewed in parts** and
still gets **one** review on the PR. Design, cost model and trade-offs:
[adr/0001-chunked-review.md](adr/0001-chunked-review.md).

- **What the AI skips:** lockfiles, vendored/build directories, generated files (name patterns
  and `@generated` / `DO NOT EDIT` markers), minified files, binaries and diffs too large for
  GitHub to return, pure renames, and `.ido.yml` `exclude`d paths. Static analysis still runs on
  every allowed file with a text diff.
- **Order:** files are ranked by risk (security-sensitive paths and code first: auth, sessions,
  tokens, crypto, SQL, shell, network, payments; then other source, config, tests, docs) and
  packed into parts that keep a directory together and put a test next to the file it tests.
- **Each part** gets triage, the specialists and the verifier on its own diff, plus a short
  overview of the whole PR (every changed file, a one-line summary of the other parts), so
  issues across files stay visible. Findings are merged: one gate, one comment per root cause
  across parts ("The same issue also appears at ..."), the usual severity threshold, comment
  cap, learnings and repeat rule, one judge, one posted review.
- **Limits:** at most `IDO_MAX_REVIEW_CHUNKS` parts and `IDO_MAX_CHUNKED_LINES` changed lines;
  the lowest-risk rest gets static analysis only. A file larger than a part is read up to
  `IDO_FULL_REVIEW_MAX_LINES` lines and marked "partly read".
- **Money:** every call stays under the existing caps (per review, day, month, installation),
  with calls running in parallel held at their worst case until they finish. The bound per big
  PR is `min(IDO_CHUNKED_MAX_USD_PER_PR, IDO_MAX_USD_PER_RUN)` **including retries**: a retried
  job continues from what its earlier attempts spent.
  Parts are started in risk order only while the planned cost of the part, the verifier of every
  started part and the judge still fit; when the next part does not fit, it and every later part
  get static analysis only. The summary says which parts were reviewed and which were not, and
  why. At the default `IDO_MAX_USD_PER_RUN` ($0.50) expect about 2-3 parts (1,200-1,800 lines of
  the riskiest code) on Sonnet/Haiku; raise that cap to review more of each big PR.
- **Time:** the review must finish inside the job timeout. Parts are started only while a part
  (`IDO_CHUNK_PART_SECONDS`) plus the verifier/judge/posting tail (`IDO_CHUNK_TAIL_SECONDS`) fit
  before the pipeline deadline (`IDO_REVIEW_DEADLINE_FRACTION` x `IDO_JOB_TIMEOUT_SECONDS`, 420 s
  by default); after the deadline no new model call starts and the review is posted, with the
  parts left listed as "stopped: time budget".
- **Re-review:** a small push to a big PR is measured on its own narrowed diff and gets a normal
  review. A review in parts that read every reviewable file is the baseline for the next push's
  incremental review; one that left anything out makes the next push a full review.

| Server setting | Default | What it does |
|---|---|---|
| `IDO_CHUNKED_REVIEW` | `true` | `false`: big PRs get static analysis only (the old behaviour). |
| `IDO_CHUNK_LINES` | `600` | Changed lines per part. |
| `IDO_CHUNK_FILES` | `15` | Files per part. |
| `IDO_MAX_REVIEW_CHUNKS` | `8` | Parts per PR that get the AI review. |
| `IDO_MAX_CHUNKED_LINES` | `5000` | Changed lines per PR sent to the AI in parts. |
| `IDO_CHUNK_PARALLELISM` | `2` | Parts reviewed at the same time. |
| `IDO_CHUNKED_MAX_USD_PER_PR` | `0` (= `IDO_MAX_USD_PER_RUN`) | Hard cap on what one review in parts may spend, retries included; never above the per-run cap. |
| `IDO_JOB_TIMEOUT_SECONDS` | `600` | RQ timeout of a review job. |
| `IDO_REVIEW_DEADLINE_FRACTION` | `0.7` | The pipeline's own deadline as a fraction of the job timeout (0.1-0.95). |
| `IDO_CHUNK_PART_SECONDS` | `120` | Time a part is assumed to take, for deciding whether to start it. |
| `IDO_CHUNK_TAIL_SECONDS` | `90` | Time kept for the verifier, the judge and posting. |
| `IDO_CHUNK_EXPECTED_OUTPUT_TOKENS` | `1200` | Output tokens per call assumed when planning which parts fit the budget. |

The single reviewer pipeline (`IDO_PIPELINE=single`) keeps the static-only fallback.

## Re-review on push (incremental review and per-PR limits)

Every push to an open pull request (`synchronize`) used to send the **whole** PR diff to the
agents again. Now:

- **Incremental review.** Ido remembers the last commit whose AI review completed
  (`reviews.models.incremental.reviewed_sha`). On a new push it asks GitHub's compare API for
  `last reviewed...new head` and sends the agents only the **PR files the push touched**, with
  all of their PR hunks and the surrounding-code window (`IDO_CONTEXT_SURROUNDING_LINES`). The
  prompt names the hunks the push changed and asks the agents to focus there; a finding may sit
  anywhere in the PR diff of a touched file (a caller in another hunk that the push broke), and
  the repeat rule and learnings stop re-reports of earlier findings. Files the push did not touch
  are not sent and get no findings (gate check `incremental_scope`). A caller in a PR file the
  push did not touch is not reviewed again, but with `IDO_REPO_CONTEXT=true` it is shown to the agents as read-only
  [repository context](#repository-context-beyond-the-diff) when it uses a function the push
  changed, together with callers and definitions in files outside the PR. Findings are anchored on the PR diff's own lines, so
  inline comments land where GitHub expects them.
  The summary starts with "Incremental review: only the hunks changed since `abc1234` ... were
  reviewed".
- **Full review instead** when the last reviewed commit is gone or is not an ancestor of the new
  head (force-push, rebase), when the base branch changed (the PR was retargeted, or the base was
  merged into the PR branch), when the compare result is truncated (300 files, 250 commits), when
  the incremental diff is not smaller than the full one, when the push touched every PR file,
  for every first review, and once after upgrading (a review stored before this feature has no
  record of the commit the AI really read, so the next push gets one full review).
- **Size limits apply to what is sent.** The full-review limit (`IDO_FULL_REVIEW_MAX_LINES` /
  `_FILES`) and static analysis see the narrowed diff, so a small push to a large PR gets an AI
  review of its own change instead of static analysis only.
- **Nothing to do.** A push that re-delivers an already reviewed head, or whose changes fall
  outside the PR diff (for example a change that was reverted), costs no AI call and posts nothing.
- **Earlier findings.** Open findings from earlier commits follow PR #14's repeat rule. Findings
  anchored on the last reviewed commit are moved to the new head's line numbers (through the
  compare diff; one compare per anchor commit, at most 5 per review, cached; a pure rename maps
  the path and keeps the lines) before matching, and open findings on code this review did not re-read are listed
  under "Still open from earlier commits" with their current line.
- **Debounce.** When several pushes arrive in a row, a queued review whose PR already has a newer
  queued or running review is closed without reviewing (audit `job_superseded`); only the newest
  push is reviewed, and it covers everything since the last review. A job defers only to a newer
  job that is running, or that was enqueued in the last `IDO_REVIEW_DEBOUNCE_MINUTES` (default
  15) **and** is confirmed waiting in the RQ queue (a row saved while Redis was down never runs).
  If the newer job then dies after its retries, the PR's latest head is re-queued once (audit
  `superseded_requeued`). Queued forced reviews collapse into one, under the same conditions; a
  `/ido review` that cannot be queued marks its job failed instead of leaving it "queued".
  Known gap: if the worker running the newer job is killed outright (the row stays "running"),
  older pushes keep deferring to it for up to the debounce window and nothing re-queues them;
  the next push or a forced `/ido review` reviews the head.
- **Per-PR limits** (push-triggered reviews only): at most `IDO_REREVIEW_MAX_PER_HOUR` AI reviews
  of one PR per rolling hour (default 6) and at most `IDO_REREVIEW_MAX_USD_PER_PR` USD of AI spend
  on one PR (default 1.00); `0` turns a limit off. Counted from `llm_spend`, so only reviews that
  really called a model count. When a limit is reached no agent runs and no inline comment is
  posted; Ido posts one short "Re-review paused" note per pause (audit `rereview_limit_hourly` /
  `rereview_limit_budget`). The spend check runs before a review, so one review can cross the
  per-PR budget by at most the per-review cap (`IDO_MAX_USD_PER_RUN`).
- **Forcing a review.** `/ido review` from a repository writer (write or admin permission), and a
  re-analyze from the dashboard or the admin API, runs a full review that is not limited. A head
  that already got a forced review in the last `IDO_FORCED_REVIEW_COOLDOWN_MINUTES` (default 10)
  is not reviewed again. `/ido review` from anyone else, **the PR author included** (on a public
  repository that can be any outsider with a fork), is treated like a push.
- **Saved cost.** Each review stores `models.incremental.saved_usd_estimate`: for an incremental
  review, its cost times (full changed lines / sent changed lines - 1), capped at the PR's average
  full-review cost; for a push skipped because nothing changed, the PR's average full-review
  cost; for a push paused by a limit, nothing (the work was not done).
  `GET /api/v1/stats/spend` sums it in `reviews.savedUsd` (with `reviews.incremental` and
  `reviews.skippedPushes`).

| Server setting | Default | What it does |
|---|---|---|
| `IDO_INCREMENTAL_REVIEW` | `true` | `false`: every push gets a full review. |
| `IDO_REREVIEW_MAX_PER_HOUR` | `6` | AI reviews of one PR per rolling hour; `0` = no limit. |
| `IDO_REREVIEW_MAX_USD_PER_PR` | `1.00` | AI spend per PR in USD; `0` = no limit. |
| `IDO_FORCED_REVIEW_COOLDOWN_MINUTES` | `10` | A forced review of a head reviewed by force this recently is skipped; `0` = off. |
| `IDO_REVIEW_DEBOUNCE_MINUTES` | `15` | A queued review defers only to a newer job enqueued within this window. |

Two jobs of one PR that run at the same time on the same head (a duplicate delivery, a `/ido review` while the webhook review runs) never both review: the one that started first does, the other closes and is re-queued only if the first one dies. "Started first" is decided under a per-PR lock (`pg_advisory_xact_lock` on Postgres; a process-local lock on sqlite, which is single-process dev/test only), so two workers starting together can never each defer to the other. A running job older than `IDO_JOB_TIMEOUT_SECONDS` does not count.

Before a review is posted, its row is claimed (`status='posting'`, covered by the same unique index as `posted`), so a forced `/ido review` and a webhook job on one head can never both post. A `posting` claim older than `IDO_JOB_TIMEOUT_SECONDS` is a crashed worker's and can be reclaimed.

A failed post frees its claim only when the error proves GitHub created nothing (a 4xx answer, or a connection that never opened). A read timeout, a 5xx, a job timeout or a killed worker may have posted the review, so the claim stays. Every reclaim (the RQ retry of the same job, or a later job after `IDO_JOB_TIMEOUT_SECONDS`) first lists the PR's reviews: a review on the claimed head whose body is the claimed summary is adopted as posted (audit `post_claim_adopted`) and nothing is posted again. If GitHub cannot be read, the reclaim stops and the job retries later. The review POST itself is never resent on a 5xx by the HTTP backoff (only 403/429 rate limits are waited out), and it carries `commit_id` = the reviewed head.

The "is a newer push already queued?" check reads RQ job status from Redis while the per-PR start lock is held; all those reads share one 0.5 s budget (an unreachable Redis counts as "not queued": the job reviews).

## API rate limits across replicas

| Variable | Default | Meaning |
|---|---|---|
| `IDO_API_RATE_LIMIT_BACKEND` | `memory` | `memory`: per-process window (one API container). `redis`: one sliding window in `IDO_REDIS_URL` shared by every API replica; while Redis is unreachable the in-memory window is used and a warning is logged (at most once a minute). After a Redis failure Redis is not tried again for 30 s (circuit breaker), so a dead Redis does not add a 0.5 s timeout to every request. |
| `IDO_API_TRUSTED_IP_HEADER` | *(empty)* | Header a trusted reverse proxy sets to the real client IP (`x-real-ip` or `x-forwarded-for`), used for the per-IP auth-failure and sign-in buckets. Empty = the socket peer. Set it only when every request reaches Ido through that proxy: any client can send any header. |

How the header is read (same rule for `IDO_PRODFIX_TRUSTED_IP_HEADER`): the **rightmost** comma-separated entry is used, because that is the one the trusted proxy wrote; entries to its left came from the client and can be forged. A value that is not an IP address is ignored (the socket peer is used). Only ONE proxy may sit in front of Ido for this to be right; with a chain (CDN → nginx → Ido), have the last proxy put the real client address in `X-Real-IP` and use that.

nginx (appends the address it saw to whatever the client sent; the rightmost entry is the real one):

```nginx
location / {
    proxy_pass http://ido-api:8000;
    proxy_set_header X-Real-IP $remote_addr;                       # IDO_API_TRUSTED_IP_HEADER=x-real-ip
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;  # or =x-forwarded-for
}
```

Caddy (v2 `reverse_proxy` sets `X-Forwarded-For` to the client address it saw, and drops a client-sent value unless `trusted_proxies` says otherwise):

```caddy
ido.example.com {
    reverse_proxy ido-api:8000 {
        header_up X-Real-IP {remote_host}   # IDO_API_TRUSTED_IP_HEADER=x-real-ip
    }
}
```

## Webhook body cap and database timeouts

| Variable | Default | Meaning |
|---|---|---|
| `IDO_DB_CONNECT_TIMEOUT_SECONDS` | `5` | Postgres connect timeout; `0` = the driver's (none). A hung database fails a request or job instead of hanging it. |
| `IDO_DB_STATEMENT_TIMEOUT_MS` | `60000` | Postgres `statement_timeout` for the app's own connections (migrations are not limited); `0` = off. |
| `IDO_CHECK_INCOMPLETE_CONCLUSION` | `failure` | Check-run conclusion when a review did not fully run (model down, budget, PR too big, items dropped from the model's answer): `failure`, `neutral` or `action_required`. Branch protection counts `neutral` as a pass. |
| `IDO_WEBHOOK_MAX_BODY_BYTES` | `26214400` (25 MB, GitHub's own cap) | Larger GitHub webhook bodies get 413 before the signature check; a chunked body is capped while it is read. |

The statement timeout is sent as the libpq `options` startup parameter (`-c statement_timeout=…`). An `options=` already in `IDO_DATABASE_URL` is kept (the URL's own `-c` settings come after, so they win), and a `connect_timeout` in the URL wins over `IDO_DB_CONNECT_TIMEOUT_SECONDS`.

- **Connection poolers.** PgBouncer and Supavisor (transaction mode) refuse the `options` startup parameter ("unsupported startup parameter: options"), so the app cannot connect. Behind one, set `IDO_DB_STATEMENT_TIMEOUT_MS=0` and put the limit on the database role instead: `ALTER ROLE ido SET statement_timeout = '60s';`.
- **Lock waits count.** `statement_timeout` includes time spent waiting for a lock, so a row lock (`SELECT … FOR UPDATE`) or the per-PR review start lock that is held for more than 60 s now cancels the waiting statement (the job fails and RQ retries it) instead of waiting forever.

The day, month and per-installation caps (`IDO_MAX_USD_PER_DAY` and friends) still apply on top.

## Repository context beyond the diff

Many real bugs need code that is not in the diff: the permission helper a removed line used to
call, the other places that rely on a check the PR narrows, what a helper the new code calls
really does. Before the agents run, Ido picks a few names from the diff and shows them, read-only,
a small sample of that code from the repository **at the PR head**:

- **What it looks for.** Calls on removed lines (a removed `require_admin(...)`): their
  definition and their other callers, ranked first when the name looks like a check (auth,
  permission, validate, sanitize, escape, limit, ...); functions the diff changes or removes, and
  the function around each change: their callers; calls on added lines: their definition;
  changed constants: their uses. Python is parsed with `ast`; JavaScript/TypeScript, Go, Java,
  PHP and Ruby use per-language patterns (cheap, sometimes wrong, never fatal).
- **Where it looks**, in this order: the diff files themselves (lines not already shown), the
  PR's other files that this review does not send (an incremental review sends only the files a
  push touched), GitHub code search (default branch only; a search hit must still contain the
  name at the PR head), and same-language files in the changed files' directories.
- **What the agents may do with it.** It is an untrusted, read-only block. Findings must still
  be anchored on lines inside the diff hunks and their evidence must be quoted from the diff:
  G0 does not accept a quote taken only from this block. Triage and the judge never see it.
- **What is never sent.** Only source files of those seven languages are read. Paths excluded by
  `.ido.yml` (`include`/`exclude`), lockfiles, vendored and generated files, secret-looking
  files (`.env*`, `*.pem`, `*.key`, keystores, `credentials*`, `secrets.*`, ...), anything under
  a `secrets/`, `credentials/`, `private/`, `keys/` or `.ssh/` directory, and production/local
  settings files are never fetched. A snippet is dropped whole when it contains secret-looking
  text: key material, provider tokens (GitHub, Slack, Stripe, OpenAI/Anthropic, Google, AWS,
  JWTs, Slack/Discord webhooks), a URL with a password, a literal assigned (any language or
  quote style) to a name with a secret word as a whole segment (`SECRET_KEY`, `apiKey`,
  `db_password`, but not `token_type`, `password_field` or `AUTH_HEADER`) when the value looks
  secret (not a word, a dotted path, a URL path or a template name), or a long mixed-case
  base64-like run with high entropy (hashes, UUIDs, paths and long identifiers pass). Known
  limit: a short password (`"hunter2!"`) or a secret passed as a positional argument is not
  recognised. Text is NFKC-normalised and stripped of zero-width
  characters first; a snippet with instruction-like text aimed at the reviewer (also split over
  comment lines) is dropped; repository text cannot close the untrusted block, copy Ido's
  "trusted instruction" marker or fake the block's random per-review delimiter.
- **Bounded.** At most `IDO_REPO_CONTEXT_MAX_TOKENS` tokens of context, counted at 3 characters
  per token for the block and its instruction together, and never more than what the agents'
  prompts leave under the per-review token cap (`IDO_MAX_TOKENS_PER_RUN`); `IDO_REPO_CONTEXT_MAX_CALLS` GitHub
  contents/directory calls and `IDO_REPO_CONTEXT_MAX_SEARCHES` code searches per review. Every
  call is one attempt bounded to 5 s of wall clock in total (getting the installation token
  included) with no retry or rate-limit sleep; after the first
  error (a limit, a 5xx, a timeout) no further call is made, and nothing starts after 15 s of
  wall clock, so the context step cannot hold a review up. Code search has its own small GitHub
  limit (about 10 a minute): when GitHub says it is low, Ido stops searching for that
  installation until the reset. File contents and results are cached in the worker's memory per
  commit, keyed by GitHub host and installation (nothing is written to disk), so a re-review of
  the same head costs no calls. Any error skips that piece, never the review.
- **Cost.** The block is extra input tokens on every agent call that receives it (one call in
  the single pipeline; each specialist and the verifier in the multi pipeline). Each review
  stores `models.repo_context` (`tokens`, `extra_input_tokens`, `usd_estimate`, files, calls);
  `GET /api/v1/stats/spend` sums them in `reviews.repoContextReviews`, `repoContextTokens` and
  `repoContextUsd` (already inside `totalUsd`), and the Usage page shows the share.

| Server setting | Default | What it does |
|---|---|---|
| `IDO_REPO_CONTEXT` | `false` | `true`: send repository context (off by default until its quality effect is measured, see `docs/report/repo_context.md`). |
| `IDO_REPO_CONTEXT_MAX_TOKENS` | `3000` | Hard cap on the rendered block, in estimated tokens. |
| `IDO_REPO_CONTEXT_MAX_CALLS` | `10` | GitHub contents/directory calls per review (cache hits are free). |
| `IDO_REPO_CONTEXT_MAX_SEARCHES` | `2` | GitHub code-search calls per review; `0` = never search. |

## When the file is wrong

A bad value never breaks a review. Ido falls back to the default for that key, keeps every valid
key, and records the problem in the audit trail (`repo_config_issues`), for example
`skip_categories: unknown ['nitpicks']`.

# Server setting: Sign in with GitHub

The dashboard can offer **Sign in with GitHub** next to the API-key form. It is off until all three
required settings below are set in the server's environment file (on a production install,
`/etc/ido/ido.env`); while it is off the button is hidden and `/api/v1/auth/github/*` answers 404.
API keys keep working exactly as before either way.

| Environment variable | Required | Default | What it is |
|---|---|---|---|
| `IDO_GITHUB_OAUTH_CLIENT_ID` | yes | empty | the OAuth app's Client ID |
| `IDO_GITHUB_OAUTH_CLIENT_SECRET` | yes | empty | the OAuth app's client secret (a secret: env file only, never git) |
| `IDO_GITHUB_OAUTH_CALLBACK_URL` | yes | empty | exactly the app's "Authorization callback URL", e.g. `https://ido.example.com/api/v1/auth/github/callback` |
| `IDO_GITHUB_OAUTH_DASHBOARD_URL` | no | `/dashboard` | where the browser lands afterwards: a path on the API's host, or an absolute URL if the dashboard is hosted elsewhere (then also list that origin in `IDO_CORS_ORIGINS`) |
| `IDO_GITHUB_OAUTH_SESSION_HOURS` | no | `8` | how long a GitHub sign-in lasts (1-168 hours) |
| `IDO_GITHUB_OAUTH_ATTEMPTS_PER_MINUTE` | no | `30` | sign-in requests per client IP per minute |
| `IDO_FORWARDED_ALLOW_IPS` | no | `127.0.0.1` (prod overlay: Caddy's `172.30.250.10`) | the only address whose `X-Forwarded-For` the API believes (docs/DEPLOY.md); never `*` |

Who can sign in: only a person whose GitHub **account id** is linked to an active Ido user; there is
no self-registration. `ido users create <login> --role VIEWER|REVIEWER|REPO_ADMIN` looks the id up
on GitHub and links it (it prints the id; check it is the right person). For users created before
this, or when the lookup failed, run `ido users bind-github <login>` (or `--github-id <n>` when
the server has no internet). `ido users list` shows `github:<id>` or `github:unlinked`.

The login alone never signs anyone in: GitHub names can be renamed and re-registered by someone
else. A person who renames their GitHub account keeps access (same id). The role is the one Ido
holds, so changing or deactivating the user takes effect on the next request. Messages people see:
no Ido user, "ask your Ido administrator to add your GitHub login"; user not linked, "ask your Ido
admin to link your GitHub account"; a different account with that login, "linked to a different
GitHub account".

## Creating the GitHub OAuth app

1. GitHub > Settings > Developer settings > **OAuth Apps** > **New OAuth App** (for an
   organisation: the organisation's Settings > Developer settings > OAuth Apps).
2. Application name: `Ido` (people see it on the consent screen). Homepage URL: your Ido address,
   e.g. `https://ido.example.com`.
3. Authorization callback URL: `https://ido.example.com/api/v1/auth/github/callback` (the same
   value goes into `IDO_GITHUB_OAUTH_CALLBACK_URL`). Leave "Enable Device Flow" off.
4. Register, then **Generate a new client secret**. Put the Client ID in
   `IDO_GITHUB_OAUTH_CLIENT_ID` and the secret in `IDO_GITHUB_OAUTH_CLIENT_SECRET` in the server's
   env file (mode 600), then restart the API container.
5. Check: `GET /api/v1/auth/methods` says `"github": true`, and the dashboard's sign-in page shows the
   button.

Ido asks GitHub for no scopes: the token can read only the public profile, Ido reads the login and
account id, then revokes the token. A GitHub App's client id and secret also work (its "user
authorization" flow is the same), but a separate OAuth app keeps sign-in apart from the review bot.


## Server setting: self-serve teams and billing

Full guide: [billing.md](billing.md). Billing is TEST MODE ONLY unless `IDO_BILLING_LIVE=1`.

| Variable | Default | Meaning |
|---|---|---|
| `IDO_SELF_SERVE_ENABLED` | `false` | every new GitHub App installation becomes a team whose installer is its admin; plan limits apply to those teams. Off: operator-run as before |
| `IDO_MARTIAN_BENCH_ENABLED` | `false` | allows `ido martian run` without `--dry-run` (paid model calls for Ido's reviewers and Martian's judge, under `--max-usd`). See [benchmark-martian.md](benchmark-martian.md) |
| `IDO_INVITE_DAYS` | `14` | how long a teammate invite stays open (1-90) |
| `IDO_BILLING_LIVE` | `false` | allow live payment keys. Off: `rzp_live_*` / `sk_live_*` / `rk_live_*` keys are refused and that provider stays off. Turning it on is the founder's decision |
| `IDO_RAZORPAY_KEY_ID` | empty | Razorpay key id (`rzp_test_...`) |
| `IDO_RAZORPAY_KEY_SECRET` | empty | Razorpay key secret (env file only) |
| `IDO_RAZORPAY_WEBHOOK_SECRET` | empty | the secret set on the Razorpay webhook |
| `IDO_RAZORPAY_PLAN_ID_TEAM` | empty | the Razorpay plan (`plan_...`, ₹699 per seat per month) |
| `IDO_STRIPE_SECRET_KEY` | empty | Stripe secret or restricted key (`sk_test_...` / `rk_test_...`) |
| `IDO_STRIPE_WEBHOOK_SECRET` | empty | the Stripe endpoint's signing secret (`whsec_...`) |
| `IDO_STRIPE_PRICE_ID_TEAM` | empty | the Stripe price (`price_...`, $15 per seat per month) |
| `IDO_BILLING_RETURN_URL` | empty | where the hosted checkout returns, e.g. `https://<dashboard>/#/team` (needed for either provider) |
| `IDO_BILLING_GRACE_DAYS` | `7` | how long a `past_due` team keeps its paid plan |
| `IDO_BILLING_MAX_SEATS` | `500` | most seats one checkout or seat change may ask for |

A provider is on only when all of its settings and `IDO_BILLING_RETURN_URL` are set. With none set,
the dashboard says "Billing is not configured" and everything else works (Free plan limits still
apply to self-serve teams). Plan limits live in the `plans` table, not in env.

## Money and data-loss guard

Server settings only (no `.ido.yml` key yet). See [moneyguard.md](moneyguard.md).

| Server setting | Default | What it does |
|---|---|---|
| `IDO_MONEYGUARD_ENABLED` | `false` | `true`: money/data line rules on every PR, a "Money/data risk: none/low/high" line on the summary, and the focused model pass on PRs that touch money or schema code. |
| `IDO_MONEYGUARD_MODEL_PASS` | `true` | With the guard on, `false` keeps the rules and the risk line but skips the money specialist (multi) and the reviewer checklist (single). |
| `IDO_MONEYGUARD_TIME_BUDGET_S` | `5.0` | Wall-clock cap for the guard's line rules per review. It stops cleanly, keeps what it found and the risk line says how many files were not checked. Head files over `IDO_STATIC_MAX_FILE_BYTES` and changed lines over 2 KB are never scanned. |

## `prodfix`: production errors (fix PRs and guarded auto-merge)

Off unless the server sets `IDO_PRODFIX_ENABLED=true` and
`IDO_PRODFIX_SECRETS_KEY`; each repository then needs its own webhook key
(`ido prodfix keys create owner/name --scheme ido`; see docs/prodfix.md
"Intake" for the one-scheme-per-key rule). Per repository:

```yaml
prodfix:
  auto_merge: true                                  # default false
  test_command: "python -m pytest -q -p no:cacheprovider tests"
  required_checks: ["test"]                         # required: none named = no auto-merge
  risky_paths: ["src/ledger/*"]                     # adds to the built-in list
```

Read from the default branch only. Everything else (the gates, the
confidence formula, server settings, the kill switch): docs/prodfix.md.

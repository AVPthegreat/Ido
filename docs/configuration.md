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
```

| Key | Default | What it does |
|---|---|---|
| `enabled` | `true` | `false` stops every review of the repository (audited as `repo_disabled`). |
| `include` | `[]` (all) | Path globs to review. Files outside them are not sent to the agents. |
| `exclude` | `[]` | Path globs never reviewed (on top of lockfiles and vendored files, which are always skipped). |
| `severity_threshold` | `low` | Findings below this severity are stored but not posted. |
| `max_inline_comments` | server setting (8) | Inline comment budget per review, 0 to 20. |
| `skip_categories` | `[]` | Finding categories this team does not want: `correctness`, `security`, `concurrency`, `performance`, `contract`, `tests`, `style`. |

## `skip_categories`

- A finding in a turned-off category, from an agent or from Semgrep/CodeQL, is **stored but not
  posted**. It keeps a visible `repo_category_off` gate check, so the dashboard shows why.
- In the multi-agent pipeline the specialist of a turned-off category (`security`, `correctness`,
  `concurrency`, `performance`, `tests`, `style`) is **not run at all**, so it costs nothing.
- The review summary on the pull request says which categories are off, so nobody mistakes
  "no style comments" for "no style problems".
- Turning `security` off is allowed (some teams run a separate security scanner) but removes Ido's
  strongest category; think twice.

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


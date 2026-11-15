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

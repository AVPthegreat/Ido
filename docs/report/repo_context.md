# Repository context beyond the diff (15 Nov 2026)

**Question.** Most bugs every Ido run missed on real_v2 "need knowledge outside the diff"
(`real_world_v2.md`): a permission helper a removed line used to call, callers that rely on a
check the PR narrowed, what a helper really does. Can Ido show the reviewer that code cheaply
and safely, and does it help?

**Status: built, tested, off by default, quality effect NOT measured yet.** The paired pilot
(below) is fully prepared but was not run: this session had no permission to load the LLM API
key. Spend for this work: **$0.00**. Until the pilot runs, `IDO_REPO_CONTEXT` stays `false`.

## What was built

`src/ido/review/repo_context.py` (settings and safety rules: `docs/configuration.md`,
"Repository context beyond the diff"):

- symbols from the diff: Python `ast` for the function around each change; per-language
  patterns for JS/TS, Go, Java, PHP and Ruby (no tree-sitter: it is not a dependency);
- per symbol: calls on removed lines get their definition and other callers (ranked first when
  the name looks like a check), changed or removed functions get their callers, calls on added
  lines get their definition, changed constants get their uses;
- sources, in order: diff files (lines not already shown), other PR files the review does not
  send (lifts PR #19's limit: an incremental review now shows a caller in a PR file the push
  did not touch), GitHub code search (own rate-limit gate, one attempt, no sleeps, at most 2
  per review), same-language files in the changed directories; everything read at the PR head
  through the contents API and cached per commit in worker memory;
- rendered as one untrusted read-only block within `IDO_REPO_CONTEXT_MAX_TOKENS` (3,000); G0
  does not accept quotes from it; triage and the judge never receive it;
- never fetched: non-source files, `.ido.yml` excluded paths, vendored/generated files,
  secret-looking files; snippets with secret-looking text or instruction-like text are dropped;
- cost per review stored in `models.repo_context` and summed by `/api/v1/stats/spend`
  (`repoContextReviews`, `repoContextTokens`, `repoContextUsd`), shown on the Usage page.

## Offline check on the pilot sample (no model, $0)

The 50 held-out cases picked for the pilot (seeded random sample of held-out ids, seed
20261115, `eval/results/repo_context/selection.json`; no labels read) were rebuilt from public
GitHub at their head commit (`trees.json`: a reversed fix uses the fix commit's first parent,
so the fix's own tests are not visible; a clean commit uses itself). The diff file stays the
dataset excerpt. Context the builder produced (`offline_context.txt`):

| | value |
|---|---|
| cases with any context | 38 of 50 |
| tokens per review, mean / median / p90 / max | 568 / 561 / 1,136 / 2,161 |
| GitHub calls per review, mean / max | 6.4 / 10 (cap) |
| code searches per review, mean | 1.3 |
| extra cost per review, single Sonnet ($2/M input) | about $0.0011 (+7% on $0.015) |

Not tuned on these cases: the output was looked at only for token and call counts. Visible
weaknesses, to fix on the tuning split, not here: library calls (`str_replace`, `floor`,
`toLowerCase`) are taken as symbols and waste searches; some snippets come from test files.

## The pilot (prepared, not run)

```
python scripts/repo_context_pilot.py select --n 50     # done: selection.json
python scripts/repo_context_pilot.py fetch             # done: trees under /tmp/claude-1001/ido-repo-context-pilot
IDO_LLM_API_KEY=... python scripts/repo_context_pilot.py run --context off --max-usd 1.2
IDO_LLM_API_KEY=... python scripts/repo_context_pilot.py run --context on  --max-usd 1.3
python scripts/repo_context_pilot.py compare <off report json> <on report json>
```

Single Sonnet, quality-v2 defaults, the only difference `IDO_REPO_CONTEXT`. `compare` prints
precision, recall and F1 with paired bootstrap 95% intervals (5,000 resamples), clean PRs
flagged, cases gained and lost, and USD per review. Expected spend about $1.6 for both runs.
With 50 cases (about three quarters buggy, the dataset ratio) the interval on a recall change will be roughly ±10 points: only
a large effect would be conclusive; a null result would mean "not shown", not "no effect".

## Limits

- Code search is emulated in the pilot by a grep over the head tree; GitHub's real search
  indexes the default branch only and ranks hits differently.
- Excerpts: in the pilot the diff file is the dataset excerpt, so definitions elsewhere in the
  same file are only found if the excerpt contains them.
- Heuristic symbol extraction outside Python: misses and wrong names are possible.

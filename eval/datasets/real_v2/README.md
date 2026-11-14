# real_v2: 407 real-world pull requests, 7 languages

407 cases (305 known bugs, 102 clean PRs: 75% / 25%) for
`ido eval run --dataset eval/datasets/real_v2`. Built 13 Nov 2026 by `scripts/build_real_v2.py`
from `sources.json`; every case is listed with its links and licence in [`SOURCES.md`](SOURCES.md).
`repos.json` holds each project's GitHub star count on that day (used only to bucket project size).

## Composition

| language | cases | buggy | clean |
|---|---|---|---|
| Python | 73 | 50 | 23 |
| JavaScript | 64 | 46 | 18 |
| TypeScript | 41 | 27 | 14 |
| Go | 62 | 50 | 12 |
| Java | 60 | 48 | 12 |
| PHP | 57 | 45 | 12 |
| Ruby | 50 | 39 | 11 |

Bug classes (what the head code does wrong): security 144, logic 83 (wrong result, crash, nil/null,
boundary), resource 28 (leaks, unbounded memory/allocation, decompression bombs), quality 21 (ReDoS and
other performance DoS), error-handling 18, concurrency 11. 224 projects.

- **real_v1 is included unchanged**: its 87 case files are byte-identical copies (same ids and splits;
  `manifest.json` lists them under `from_real_v1`; a test checks this).
- **152 new buggy cases come from GitHub Security Advisories** (Go, Maven, Composer, RubyGems, pip, npm
  ecosystems): the advisory's fix commit, kept when it touches 1 or 2 non-test source files and 3 to 45
  changed lines, at most 2 cases per project. Each is the fix **reversed** (base = fixed file, head = the
  code before the fix), exactly as in real_v1.
- **93 new buggy cases come from bug-fix pull requests** that the project itself labelled as a bug (for
  example `kind/bug`, `type: bug`, `Bug`) or titled as a fix, in large projects (Prometheus, Consul, etcd,
  Gitea, Spring, Jackson, Netty, Symfony, Composer, Laravel, RuboCop, Rails, Sidekiq, pandas, Black,
  Celery, webpack, Mocha, typescript-eslint, Vite, Prisma, tRPC, ...). The case commit is the PR's merge
  commit diffed against its first parent, reversed. These carry most of the non-security classes.
- **75 new clean cases** are ordinary merged commits (refactors, small features, performance) from large
  projects in the 7 languages, applied forward. "Clean" means no known bug, not proven bug-free.

## How the labels were made (read this)

Candidates were built with automatic labels (the head lines the fix changed; where the fix only added a
check, the head lines around the missing spot). **Every candidate was then read by an AI labelling agent
(Claude, a separate context from the one that runs the benchmark), not by a human**, following a written
brief: keep or drop (drop when the diff does not plausibly contain the described bug, the fix is mixed with
unrelated changes, the reversal would not bring the bug back, or the reader is unsure), pick the class,
write one line on what the head code does wrong (the `why` in `ground_truth`), and narrow the labels.
Of 405 buggy candidates read, 366 were judged usable; 245 were taken (balanced by language, all
non-logic bug-fix PRs kept). **118 of the 245 have hand-narrowed labels** (`labels` in `sources.json`, with a
`narrowed` note saying what was removed: imports, comments, moved lines, renames, unrelated hunks).
Clean candidates were screened the same way: 174 read, 110 judged neutral, 75 taken (round-robin by
language); bug fixes, reverts, docs/format-only and version-only commits were dropped. The integrating
agent spot-checked 6 labelled cases by reading the diff. Nothing was checked by a human; a human audit of
a sample is the obvious next step.

## What is stored, splits, licences

Same as real_v1: an excerpt of each file (the changed region widened to its top-level block plus 40 lines,
at most about 400 lines), excerpt-relative line numbers, neutral titles (`Update <file>`), no
description. Splits: real_v1 cases keep theirs; new cases are `tuning` at positions 0 and 2 of every 5 per
group (by case id): 167 tuning, 240 held out. No prompt was tuned on this dataset.

Most projects are MIT, Apache-2.0 or BSD. **25 cases come from copyleft or unclear-licence projects**
(AGPL-3.0: nextcloud/server, grafana/loki, AzuraCast, ua-parser-js, Ech0; GPL-3.0: gonic, poweradmin;
LGPL-2.1: xwiki-rendering, xml-security, geotools; GitHub reports no licence for socket.io-parser,
mantisbt, xdocreport, papercrop). Each case records its project's licence; the excerpts are short and used
only for evaluation, but drop these cases (`source.license`) before publishing the dataset outside the
private repository.

## Limitations

- Labels are AI-read, not human-read (see above). Expect a few wrong or debatable labels; at 305 bugs a
  handful moves recall by about 1 point.
- A reversed fix is not the same as a real bug-introducing PR: it is small and focused.
- Concurrency (11) and error-handling (18) are still small groups; their per-class numbers are rough.
- Excerpts drop the rest of the repository; every reviewer works under that limit.

# real_v1: real-world pull requests from public GitHub projects

87 cases (60 known bugs, 27 clean PRs) for `ido eval run --dataset eval/datasets/real_v1`.
Built 13 Nov 2026 by `scripts/build_real_v1.py` from `sources.json`; every case is listed with
its links and licence in [`SOURCES.md`](SOURCES.md).

## Where the cases come from

- **Buggy (60): real fix commits named by a GitHub Security Advisory**, in 52 popular Python and
  JavaScript/TypeScript projects (django, werkzeug, requests, tornado, aiohttp, starlette, pip,
  setuptools, pydantic, express, axios, qs, lodash, minimist, handlebars, marked, dompurify,
  node-tar, undici, vite, hono, fastify, mongoose, sequelize, and more). Candidates were pulled
  from the GitHub Advisory Database (`/advisories?affects=<package>`), kept when the fix commit
  touches 1 or 2 non-test source files and 2 to 60 changed lines, and then read by hand.
- Each buggy case is **the PR that would introduce the bug: the fix, reversed.** Base = the file
  after the fix, head = the file before it (the vulnerable parent). The labelled bug lines are the
  head lines the fix changed; when the fix only *added* a check, the label is the head line where
  that check is missing. A bug whose fix touched several hunks lists them under `locations`; a
  review comment within 2 lines of any of them counts as finding that one bug (still one bug).
  11 cases had their automatic labels narrowed by hand (import lines, moved lines and doc-tests
  that the fix also touched were removed from the label; see `labels` in `sources.json`).
- **Clean (27): ordinary merged commits** (refactors, small features, performance changes) from
  the same kind of projects, applied forward. "Clean" means **no known bug**, not proven bug-free.
- Bug class by what the bug does: `security` (47: injection, XSS, traversal, auth, prototype
  pollution, header leaks, ...), `logic` (7: crashes, infinite loops, null dereference) and
  `quality` (6: ReDoS and other performance DoS). Languages: Python 43, JavaScript 36,
  TypeScript 8.

## What is stored

Only an excerpt of each file: the changed region widened to its enclosing top-level block plus
40 lines of context (at most about 400 lines). Line numbers are excerpt-relative. PR titles are
neutral (`Update <file>`) with no description, for buggy and clean cases alike, so neither the
title nor the case id gives the answer away. The repositories are under permissive licences
(MIT, BSD, Apache-2.0; bleach reports `NOASSERTION` on GitHub but is Apache-2.0); each case keeps
its source URL and licence.

## Splits

Deterministic and stratified per group (positions 0 and 2 of every 5, by case id): `tuning` = 36,
`heldout` = 51. No prompt or threshold was tuned on this dataset at all (the prompts are the ones
tuned on bench_v1), so both halves are effectively held out; the split is kept for later tuning.

## Limitations

- 87 cases, one run per configuration: a 95% interval on a recall of 0.5 over 60 bugs is about
  +-0.13. Small differences between configurations are noise.
- A reversed fix is not the same as a real bug-introducing PR: the diff is small and focused, and
  sometimes reads like a removal of a check, which a reviewer may find easier (or harder) than a
  bug hidden in a large feature PR.
- Security advisories dominate the buggy half, because their fixes are labelled and public.
- Clean means "no known bug": a reviewer comment on a clean PR is counted as a false alarm even if
  it happens to be right.
- Excerpts drop the rest of the file and the rest of the repository, so cross-file context is
  missing for every reviewer, Ido and the baselines alike.

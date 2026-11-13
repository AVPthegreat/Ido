# Ido on real-world pull requests (real_v1, measured 13 Nov 2026)

**Question.** Ido scored F1 0.95 to 0.99 on our own synthetic benchmark (bench_v1, planted bugs).
Does it hold up on code from real projects, and how cheap can a review be without losing quality?

## What was tested

- **87 real pull requests** from 52 popular open-source projects (Django, Werkzeug, requests,
  Tornado, aiohttp, Starlette, pip, pydantic, Express, axios, qs, lodash, Handlebars, DOMPurify,
  node-tar, undici, Vite, Hono, Fastify, Mongoose, Sequelize, ...). Python 43, JavaScript 36,
  TypeScript 8. Dataset, sources and licences: `eval/datasets/real_v1/` (README, SOURCES.md).
- **60 buggy PRs**: real security-advisory fixes (GitHub Advisory Database), **reversed**, so the PR
  re-introduces the real bug (47 security, 7 logic, 6 performance/ReDoS). The labelled lines are the
  lines the fix changed, read by hand.
- **27 clean PRs**: ordinary merged commits from the same projects, to measure false alarms.
- Each configuration reviewed all 87 PRs with the real model (Claude Sonnet 5.5 / Haiku 5.5), the
  same scorer as bench_v1 (a comment counts when it is within 2 lines of a labelled bug line).
  Baselines: Ido's static layer alone (Semgrep) and PR-Agent 0.49 `/review` on Sonnet 5.5.

## Results (all 87 PRs)

| configuration | precision | recall | F1 | clean PRs flagged | USD / review | p50 latency |
|---|---|---|---|---|---|---|
| static only (Semgrep, Ido rules) | n/a (0 comments) | 0% | 0.00 | 0% | $0 | 4.1 s |
| **single reviewer, Sonnet** (default model), 2 runs | 85%, 84% | 73%, 70% | **0.79, 0.76** | 11%, 11% | $0.0101 | 9.6 s |
| **single reviewer, Haiku**, 2 runs | 83%, 90% | 73%, 73% | **0.78, 0.81** | 11%, 4% | **$0.0010** | 11.8 s |
| multi-agent (default routing) | 86% | 70% | 0.77 | 15% | $0.0132 | 19.0 s |
| multi, security agent on Haiku | 83% | 65% | 0.73 | 19% | $0.0067 | 19.2 s |
| multi, every agent on Haiku | 82% | 67% | 0.73 | 11% | $0.0026 | 19.9 s |
| PR-Agent (Sonnet) | 51% | 93% | 0.66 | 70% | $0.0122 | 9.0 s |

Full tables (held-out split, per class, per language, per project, cost per stage, a stricter
re-scoring): `eval/results/real/results.md`. Charts:

![Precision, recall, F1](../../eval/results/real/real_v1-quality.svg)
![Cost vs F1](../../eval/results/real/real_v1-cost-vs-f1.svg)
![Cost by stage](../../eval/results/real/real_v1-cost-by-stage.svg)
![Recall by class](../../eval/results/real/real_v1-recall-by-class.svg)

## What it means

1. **Real code is harder than our synthetic set, but Ido still meets the F1 target.** F1 dropped
   from 0.95-0.99 to 0.76-0.81 and recall to about 70-73%. Precision stayed at 83-90%. The
   single-reviewer pipeline is at or just above the 0.75 target on every run. On the 51 held-out
   PRs single scores F1 0.78-0.82. Clean PRs flagged: 4-19% across the Ido runs. That is near the
   15% target, not clearly under it.
2. **Ido is much quieter than PR-Agent.** PR-Agent finds more of the bugs (93%), but it comments on
   70% of the clean PRs and half of its comments are not the bug. Its comments also span wider line
   ranges (median 4 lines against Ido's 2). When every comment is cut to its first line, PR-Agent
   falls to recall 82%, F1 0.58; Ido barely moves (single Sonnet 0.75, single Haiku 0.78).
3. **Static analysis found none of the 60 real bugs, and it raised no false alarms.** Semgrep ran
   on every file (46 Python, 36 JavaScript, 9 TypeScript; the JS rules cover TS too). Run directly
   over all 91 head files, it matched nothing anywhere, so the cause is not language support and
   not the changed-lines filter. **The cause is rule coverage.** Ido ships 16 rules for Python and
   JS. They target application-level sink patterns: SQL built from strings, `shell=True`, `eval`,
   `yaml.load`, `verify=False`, Flask/Express request-to-file and request-to-HTML. The real bugs
   are library-internal and have no such sink. Examples: a missing `__proto__` check, a regex
   that backtracks, a header kept across redirects, an escape removed from a template helper, a
   `scheme` check dropped from a redirect guard. Catching them would take semantic reasoning or
   project-specific rules. The LLM layer supplies the first; the second does not exist yet. On
   bench_v1, static found 19% only because many of those planted bugs are exactly the patterns
   the rules were written for.
4. **The multi-agent pipeline does not pay for itself on these PRs.** It costs 30% more than single
   and runs twice as slowly, with no better F1. Its money goes to two Sonnet stages: the security
   specialist (52%) and the verifier (37%). The PRs are small: 1-2 files and a median of 6
   changed lines. The extra depth of multi is meant for large mixed PRs, and this dataset does not
   test that.

## Cost reduction (the founder's question)

- **Recommendation: run the single reviewer on Haiku 5.5** (`IDO_PIPELINE=single`,
  `IDO_LLM_MODEL=anthropic/claude-haiku-5-5`). It costs **$0.0010 per review, 90% less** than
  single on Sonnet ($0.0101) and **92% less** than today's multi default ($0.0132). F1 was 0.78
  and 0.81 against Sonnet's 0.79 and 0.76. The difference is inside the run-to-run spread. That is
  about **$0.002 per real bug found**, or about $1 per 1,000 PRs. It is about 3 s slower (p50 11.8
  s against 9.6 s), still far inside the 60 s bound.
- Cheaper multi variants save money (all-Haiku multi: -80%) but stay below single on F1 (0.73).
- **Logic recall on Haiku: 3/7 and 4/7, against Sonnet's 5/7 and 4/7.** That is about one bug in
  seven, and the cases involved are known. Two logic bugs are missed by every model and run:
  `pillow_01` (an infinite loop that needs the TIFF frame logic) and `socketioparser_01`
  (`length > 0` replaced by a type check). The differences come from two cases. `nodetar_01`, an
  uncaught exception from a NUL byte in a PAX header, is caught by Sonnet in one run, missed in
  the other, and missed by Haiku both times. `qs_01`, a crash on `null` entries, is missed by
  Haiku in one of its two runs. With 7 logic bugs this is within noise: one case is 14 points of
  recall. If logic bugs matter most, a middle option is to keep Sonnet only for the reviewer of
  PRs that touch parsers or decoders. We did not test that.
- Not done, with reasons. Prompt caching: system prompts are about 1,000 tokens, below the
  cacheable minimum. In multi the shared part (the diff) comes after a different system prompt
  for each agent, so it cannot be cached. Static-first gating: static flagged nothing here, so
  gating the LLM on static signals would drop recall to zero. Smaller output caps: output is
  already small (about 600 tokens a review on Sonnet). No production default was changed; this is
  a recommendation.

## Limitations (read before quoting the numbers)

- 87 PRs and two runs at most per configuration. A recall of 0.7 over 60 bugs has a 95% interval of
  about +-0.12. Differences under about 0.05 F1 are noise.
- A reversed fix is not the same as a real bug-introducing PR. It is small, focused, and often reads
  as "a check was removed". Security advisories dominate the buggy half.
- "Clean" means no known bug, not proven bug-free. A correct comment on a clean PR counts as a
  false alarm.
- Each case holds an excerpt of the file (the changed block plus 40 lines), with no rest of the
  repository. Every reviewer works under that limit.
- Nothing was tuned on this dataset. PR-Agent crashed on 3 of the 87 PRs; those count as misses.

Spend for all of this: about $5.10 of the $50 budget (`eval/results/real/SPEND.md`).

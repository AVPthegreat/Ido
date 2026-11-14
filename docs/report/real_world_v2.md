# Ido on 407 real pull requests in 7 languages (real_v2, measured 13-14 Nov 2026)

**Question for a founder.** Where is Ido good, where is it weak, what does a review cost, and how does it
compare with the AI reviewers people already pay for?

**Short answer.** On 407 real PRs Ido's best configuration (one reviewer on Sonnet) catches 4 in 5 known
bugs (recall 80%), 78% of its comments land on a real bug, and it comments on only 10% of clean PRs. The
multi-agent pipeline scored the same F1 once (0.79) and 0.75 on a repeat. The open-source PR-Agent on the same model finds almost every bug by location (98%) but comments on
75% of clean PRs and more than half its comments are not the bug. Ido's LLM cost is about **$0.012 per
review, $0.71 per developer-month**; paid tools list at **$19-$90 per developer-month**. Ido's own static
rules found **nothing** on real code: all of Ido's value comes from the LLM layer.

## What was tested

- **407 PRs from 224 public projects** (`eval/datasets/real_v2/`, README and SOURCES.md): Python 73,
  JavaScript 64, TypeScript 41, Go 62, Java 60, PHP 57, Ruby 50. **305 contain one known bug, 102 are clean.**
  The 87 real_v1 cases are included unchanged.
- Buggy PRs are **real fixes, reversed** (the PR re-introduces the bug): 212 from GitHub Security Advisories,
  93 from merged PRs the project itself labelled a bug fix. Classes: security 144, logic 83, resource 28,
  quality (ReDoS/performance DoS) 21, error-handling 18, concurrency 11.
- Labels (which lines hold the bug) were read and narrowed by an **AI labelling agent, not a human**;
  118 of the new cases were narrowed. Clean PRs are ordinary merged commits screened the same way.
- Every configuration reviewed all 407 PRs with the real model. A comment counts when it is within 2 lines
  of a bug line. Two stricter scorings are also reported: first line only, and an LLM judge that checks
  the comment actually names the bug.

## Results (all 407 PRs, one run each unless noted)

| configuration | precision | recall | F1 (95% CI) | clean PRs flagged | p50 / p95 latency | USD / review | USD per bug found |
|---|---|---|---|---|---|---|---|
| static only (Semgrep, Ido rules) | n/a (0 comments) | 0% | 0.00 | 0% | 4.2 / 5.0 s | $0 | n/a |
| **single reviewer, Sonnet 5.5** | 78% | 80% | **0.79** (0.76-0.82) | **10%** | 10.7 / 17.7 s | $0.0118 | $0.020 |
| single reviewer, Haiku 5.5 (2 runs) | 77%, 76% | 75%, 73% | 0.76, 0.75 | 15%, 13% | 12.7 / 21 s | **$0.0012** | $0.002 |
| multi-agent (default routing), 2 runs | 79%, 78% | 79%, 72% | 0.79, 0.75 | 13%, 10% | 21 / 32 s | $0.0135 | $0.024 |
| multi-agent, every agent on Haiku | 80% | 74% | 0.77 (0.73-0.80) | 14% | 22.3 / 34.6 s | $0.0029 | $0.005 |
| PR-Agent 0.49 `/review` (Sonnet 5.5) | 44% | 98% | 0.61 (0.58-0.64) | 75% | 9.9 / 14.8 s | $0.0128 | $0.017 |

**Stricter scoring.** First line only: single Sonnet 0.72, multi 0.76, Haiku 0.75, PR-Agent 0.55. With the
judge (the comment on the bug's lines must name that bug; Sonnet 5.5 judge, titles only, so a lower bound):
single Sonnet catches 204 of 305 bugs **for the right reason** (67%), multi 194 and 188 (64%, 62%), Haiku
186 and 180 (61%, 59%), multi all-Haiku 176 (58%). PR-Agent could not be judged fairly: its comment titles are categories ("Possible Bug") and our
driver did not store its explanation text (fixed in the driver for the next run).

Charts: `eval/results/real_v2/real_v2-quality.svg`, `real_v2-cost-vs-f1.svg`, `real_v2-recall-by-class.svg`,
`real_v2-recall-by-language.svg`, `real_v2-fpr-by-language.svg`, `real_v2-cost-by-stage.svg`. Every table:
`eval/results/real_v2/results.md`.

## Where Ido wins

- **Quiet and precise.** 10% of clean PRs get a comment (single Sonnet) against PR-Agent's 75%; on Java and
  TypeScript single Sonnet flagged 0 clean PRs. A developer sees about one false alarm in ten PRs, not three
  in four.
- **Real bugs across languages and classes, not only security.** Single Sonnet: Java 92%, Ruby 87%, PHP 84%;
  logic 81%, resource leaks 86%, error-handling 83%. Examples caught in all 7 Ido LLM runs: `etcd_02` (a read
  lock released before values are copied, so a re-mmap can crash the server), `loki_03` (a lock that does not
  cover the WAL write, so concurrent appends write records out of order), `dubbo_04` (`toBoolean("off")`
  returns true), `nacos_01` (catching only `Exception`, so an `Error` silently kills a periodic task),
  `orghl7fhircore_02` (inflating with no size limit: a zip bomb), `concurrentruby_01` (a CAS loop that never
  ends on NaN).
- **Cheap to serve.** Haiku single costs $0.0012 a review; even the best configuration is about a cent.

## Where Ido loses

- **It misses about 1 in 5 bugs, and PR-Agent misses almost none by location.** 24 bugs were missed by all
  7 Ido LLM runs; PR-Agent's comments landed on 20 of them (the only bug Ido caught in every run and PR-Agent
  missed is `pythonmultipart_01`, an arbitrary file write). Typical misses need knowledge outside the diff:
  `express_01` (XSS via the HTML body of `res.redirect()`), `dompurify_01` (prototype-pollution tampering),
  `etcd_05` (a range normalised before the permission check, bypassing auth), `sqlparse_01` and `lodash_01`
  (ReDoS regexes), `rubocop_02` (keyword-splat arguments skipped by a style check).
- **Weak spots by language and class.** JavaScript recall is low in every Ido run (54-67%). Haiku is poor
  on TypeScript (37% and 41% against Sonnet's 74%). ReDoS/performance bugs are single Sonnet's weakest class
  (57%), and concurrency (11 cases) swings from 45% to 82% between runs: too few cases to call.
- **Static analysis adds nothing on real code.** 0 findings on 407 PRs, including Go and Java where Ido has
  rules. The rules target textbook sinks (`eval`, `shell=True`, SQL strings); real bugs are library-specific.
- **Multi-agent does not pay for itself here.** F1 0.79 and 0.75 over two runs (single Sonnet: 0.79), 12-16%
  more cost, twice the latency. The PRs are small (median 9 changed diff lines); multi is designed for large mixed PRs, which this
  dataset does not test.

## Cost, quality and the recommended default

The cost/quality frontier (no other run is both cheaper and better) is single Haiku ($0.0012, F1 0.75-0.76),
multi all-Haiku ($0.0029, 0.77) and single Sonnet ($0.0118, 0.79); multi's first run ($0.0137, 0.79) also
touches it, but its repeat fell to 0.75. **Recommended default: the single reviewer on Sonnet** (best quality, lowest
false-alarm rate, half the latency of multi). On real_v1 we had recommended Haiku; with 7 languages Haiku
loses about 4 F1 points, 5-7 recall points and has more false alarms (13-15%), and it collapses on TypeScript.
Offer Haiku only as a budget tier. No production default was changed by this work.

## Cost comparison (list price is NOT cost-to-serve)

Assumption: **60 reviews per developer per month** (about 3 PRs a working day, one review each; re-reviews on
every push would multiply Ido's cost, not the per-seat prices). Ido's figure is LLM tokens only at public API
prices; server, storage and support are not included. Competitor prices are their published list prices,
read on their official pages on **13 Nov 2026** (`eval/results/real_v2/competitors.json` has every URL).

| tool | what you pay (published) | per developer-month at 60 reviews |
|---|---|---|
| **Ido, single Sonnet** (measured cost-to-serve) | $0.0118 per review | **$0.71** |
| Ido, single Haiku (measured cost-to-serve) | $0.0012 per review | $0.07 |
| PR-Agent self-hosted (measured, our LLM bill) | $0.0128 per review | $0.77 |
| CodeRabbit ([pricing](https://www.coderabbit.ai/pricing)) | Essentials $30 ($24 annual), Team $60, Advanced $90 per dev | $24-$90 |
| GitHub Copilot code review ([plans](https://docs.github.com/en/copilot/get-started/plans)) | Business $19, Enterprise $39 per seat incl. AI credits; GitHub estimates a review at about $1.50 of credits (Balanced) | $19-$39 seat, more if credits run out |
| Cursor Bugbot ([docs](https://cursor.com/docs/bugbot)) | Cursor plan $30+ per user plus usage, average review $1.00-$1.50 | about $60-$90 usage + seat |
| Qodo hosted ([pricing](https://www.qodo.ai/pricing/)) | '$30' with pooled credits, about 14 reviews per 2,000 credits; no clear per-seat price | not comparable per seat |
| Greptile ([pricing](https://www.greptile.com/pricing)) | no seat fee, $1 per credit, base review 1 credit | about $60 |
| Graphite AI review ([pricing](https://graphite.com/pricing)) | Team $40 per user per month (annual), unlimited AI reviews | $40 |
| Gemini Code Assist ([notice](https://developers.google.com/gemini-code-assist/docs/deprecations/consumer-code-review)) | free GitHub reviewer shut down 17 Jul 2026; Enterprise preview price not published | not published |

The rows "at 60 reviews" for Copilot, Bugbot and Greptile are our arithmetic on their published per-review
rates. Ido's margin room is large, but a real price must also cover hosting, support and re-reviews.

## Comparison matrix (the demo-day slide)

M = measured by us on real_v2; P = published on the vendor's official page (13 Nov 2026, URLs in
`eval/results/real_v2/matrix.json`, which a slide or website can render); V = vendor's own claim, not
verified; H = pending the separate GitHub head-to-head; – = not measured / not published. We never estimate
a competitor's accuracy.

| metric | Ido | CodeRabbit | Copilot review | Cursor Bugbot | Qodo (PR-Agent / hosted) | Greptile | Graphite | Gemini Code Assist |
|---|---|---|---|---|---|---|---|---|
| 1 bugs caught (recall) | M 80% | H | – | – (V: "more than half of bugs found are fixed") | M 98% by location (PR-Agent); V: F1 60% on Qodo's own benchmark | – | – | H |
| 2 comments that are right (precision) | M 78% | H | – | – | M 44% | – | – | H |
| 3 false alarms on clean PRs | M 10% | H | – | – | M 75% | – | – (V: "<5% negative comment rate") | H |
| 4 security bugs caught | M 82% (118/144) | H | – | – | M 98% by location | – | – | H |
| 5 time to first review | M 10.7 s p50 (review call) | P "within minutes" | – | – | P ~30 s per command (PR-Agent) | P ~3 min average | P "seconds" (no figure) | – |
| 6 price per dev-month | M cost-to-serve $0.71 (no list price yet) | P $24-$90 | P $19-$39 + credits | P $30+ seat + ~$1-1.50/review | P free (own LLM) / '$30' pooled credits | P $1/review credit | P $20-$40 annual | P not published (free tier shut down) |
| 7 explains why + suggests a fix | P yes; fix PR via `/ido fix` | P yes, one-click fixes | P yes, apply in a couple of clicks | P yes, Autofix agent | P yes, committable suggestions | P yes, "Fix with your Agent" | P yes, fixes become commits | P review comments; fixes not described |
| 8 privacy / self-hosting | P self-hosted, any LLM provider | P SaaS, SOC 2; self-host on Enterprise | P GitHub-hosted, no training on Business data | P SaaS, zero-retention with providers | P PR-Agent self-hosted; hosted on-prem on Enterprise | P SaaS, SOC 2; self-host on Enterprise | P SaaS, SOC 2 | P Google Cloud |
| 9 audit trail / human sign-off | P append-only audit; human resolves every finding; never approves | P optional auto-approve; audit logs on Enterprise | P optional approvals | P comments + optional blocking check | P optional auto-approve; no audit log | – | – | – |
| 10 setup + platforms / languages | P self-host + GitHub App; GitHub only; measured 7 languages | P minutes; GitHub, GitLab, Bitbucket, Azure; all languages | P a setting; GitHub; any language | P dashboard; 4 platforms | P CLI/Action/Docker; 5 platforms | P 5 min; 6 platforms; 13 languages | P GitHub only | P GitHub only |

Ido's honest gaps in this table: GitHub only, self-hosting takes real setup work, and no list price yet.

## Limitations (read before quoting)

- **One run per configuration** except single Haiku (F1 0.760, 0.747) and multi (0.793, 0.750). The multi
  repeat moved by 0.04: run-to-run noise is as large as most differences between configurations here. Single
  Sonnet was run once. Bootstrap F1 intervals are about ±0.03.
- **Labels were made by an AI agent, not humans**, from real fixes; a few will be wrong. New v2 cases came out
  easier than the human-curated real_v1 cases (single Sonnet recall 82% against 70%), likely because the
  labeller dropped unclear fixes; that flatters every tool equally.
- **Reversed fixes** are small, focused diffs in which "the changed hunk is the bug". That hands location
  credit to any reviewer that comments on every hunk, which is why PR-Agent's 98% recall must be read next to
  its 75% false-alarm rate. Large, mixed PRs are not tested.
- **Clean means no known bug**, not proven bug-free.
- **Excerpts only** (the changed region plus 40 lines); no repository context for any tool.
- **Latency** includes Semgrep and was measured with up to five runs in parallel on a 4-core machine; it is not
  GitHub webhook-to-comment time.
- **The LLM judge** is the same model family as the reviewers and sees comment titles only; treat it as a
  lower bound. **Competitor accuracy is not measured here** (CodeRabbit and Gemini are in the separate
  head-to-head); prices change often and were read on one day.
- 25 cases come from copyleft or unclear-licence projects; drop them before publishing the dataset.

Spend: about **$26 of the $35 budget** (`eval/results/real_v2/SPEND.md`; about $1.8 of it is an estimate for three runs
that a script timeout killed before they wrote a report). Nothing was tuned on this dataset.

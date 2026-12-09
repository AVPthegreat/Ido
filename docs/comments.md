# What Ido posts on a pull request

Code: `src/ido/review/poster.py` (renderer), `src/ido/review/check_run.py` (check run).
Snapshots of every shape below: `tests/snapshots/comments/*.md`. Three full examples (clean PR,
many findings, a proven finding), each rendered and as markdown source, are in
[`docs/examples/comments/`](examples/comments/); the test fails if they drift from the renderer.
Regenerate both after an intended change with
`IDO_UPDATE_SNAPSHOTS=1 uv run pytest tests/unit/test_comment_render.py`, then review the diff.

The layout is a presentation change only: no flag, no change to what is found or posted.
Teaching mode keeps its own comment renderer (`docs/teaching.md`), with the same evidence and
confidence rules.

## Colour on GitHub

GitHub strips custom colour, HTML styles and most HTML. Colour comes from two things only:

- emoji severity badges: 🔴 **Critical**, 🟠 **High**, 🟡 **Medium**, 🔵 **Low**;
- code, `diff` and ```` ```suggestion ```` blocks.

The proof of a finding is never hidden: the quoted diff lines, with file and line, sit open
directly under the title. Only secondary detail (verifier note, which tools found it, the proof
test, the finding key) sits in a collapsed `<details>` block.

Confidence is shown as a whole percent, `95% confident`, in the summary table and on every
finding. It is rounded **down** and capped at 99: 0.999 shows as 99%, and nothing is ever shown as
100% certain (`confidence_percent()` in `poster.py`).

## Inline comment (one per finding)

1. Header: badge · `category` · **title** · `91% confident` (`Possible issue:` before the title
   when the verifier only found it plausible).
2. **Evidence** · `file:line` (or `file:start-end`), then the exact lines quoted from the diff in
   a code block (at most 4 quotes, 300 characters each). Open, never folded. With no quote the
   line is `**Where:** file:line`.
3. `✅ Proven: test fails on this PR` when a proof is attached (hook below).
4. **Why it matters:** the description, at most 600 characters.
5. **💡 Suggested fix:** the prose, then the fix's first code block. It becomes a one-click
   ```` ```suggestion ```` only when the fix is written as a suggestion block **and** the finding is
   one line (every comment is anchored on one line, and GitHub replaces exactly the commented
   lines) **and** the block is exactly one line **and** the gate did not clamp the anchor
   (`anchor_clamped`: the model pointed at other lines). Any other code stays a plain code block,
   so a click never replaces the wrong lines.
6. Collapsed **Verifier and details** (**Test, verifier and details** with a proof): verifier
   note, static-tool provenance, the proof test with its command and output, and
   `key · verification`.

Because the evidence comes first, a comment cut at the 4,000-character limit still shows it.
A cut never removes the `key · verification` line either: it is appended as the comment's
last block after the cut (`_cap(..., keep=...)`), so a proof edit can still find the
finding (it normally edits by the comment id recorded when the review posted, see
docs/proof.md).

Example (`tests/snapshots/comments/one_finding_inline.md`):

`````markdown
🟠 **High** · `security` · **Webhook handler charges twice on retry** · 91% confident

**Evidence** · `app/payments/webhook.py:42`

```python
charge = create_charge(order, amount)
```

**Why it matters:** Razorpay retries a webhook until it gets a 2xx. ...

**💡 Suggested fix**
...

<details>
<summary>Verifier and details</summary>

**Verifier:** create_charge runs before the check.

`F-7Q2K1` · verified: G0 + G2 CONFIRMED

</details>
`````

Teaching mode follows the same rule (`docs/teaching.md`): the quoted lines and `file:line` open
under the title, confidence as a whole percent.

### Proof hook (P0-1)

`format_inline_comment(g, proof=Proof(failed=True, test_code=..., command=..., output=...))`
adds the proven line (under the evidence) and puts the test, the command to run it and its
output in the details.
`failed=False` says the test passed, so the finding is *not* called proven. The pipelines do not
pass a proof yet; the proof-carrying-findings work fills it in.

## Summary (the review body)

- **Clean PR:** one line, `✅ Ido found nothing worth your time in this PR.`, then the receipt.
  The model's own summary is not shown. Only notes that limit what "nothing found" means
  (truncated diff, skipped files, categories switched off, chunked coverage, ignored injection
  text) add a collapsed "Review details" block.
- **Findings:** a one-row table (verdict, counts by severity, number of files), one row per
  finding (badge, title, `file:line` linked to the reviewed commit, `95% confident`; at most 10
  rows), findings
  still open from earlier commits, the model's summary (600 characters) and a collapsed
  "Review details" block (rejected candidates, skipped files, static analysis, prompt and model).
- **Receipt (last line, every review):** `N findings · cost $0.0xx · model <name> · <seconds>s`.
  Cost is the review's metered LLM spend (the budget guard's run total, retries of the same job
  included; `$0.000` with the fake or offline client). Model is the model(s) that ran (multi
  pipeline: unique models, `a + 2 more` beyond two). Seconds is wall time of the pipeline run.

### Safety of the layout

The tables and `<details>` blocks are ours. Every untrusted piece (model text, PR paths, quoted
code) is sanitized on its own before it is placed (`src/ido/github/sanitize.py`):

- **Code blocks are re-fenced.** Fences in model text are found with CommonMark's rules (0-3
  spaces of indent, ```` ``` ```` or `~~~`, a closer of the same character at least as long with
  nothing after it) and every block is emitted again with Ido's own backtick fence, longer than
  any backtick run inside it. A model fence is never passed through, so no "closing" line can
  turn the rest of the block into live markdown. An unterminated fence runs to the end of the
  text and is closed. A field cut by `sanitize_comment` that ends exactly on a fence's closing
  line keeps that line raw (escaped as text it would leave the fence open).
- **Layout fences are unique per comment.** Every fence the review layout writes (evidence,
  fix code, proof test, command and output) is one backtick longer than the longest backtick
  run anywhere else in the comment (three at least): `format_inline_comment` lays the comment
  out once with placeholder fences to measure, then for real. No fence in model text can close
  a layout fence. Model text, the fix and the proof have runs of more than 16 backticks
  shortened first, so layout fences stay short (at most 18 backticks).
- **Outside code**: raw HTML, HTML comments, images, links and bare URLs are removed; `[` and
  `<` are backslash-escaped, so no link, reference link, footnote or HTML can form; every `@`
  followed by a letter or digit (users, `@org/team`, `&#64;` entities) gets a zero-width joiner
  so GitHub never pings. Issue and PR cross-references (`#12`, `owner/repo#12`, `GH-12`) get a
  zero-width joiner after the `#` (or `GH`), so GitHub links nothing and leaves no backlink on
  another repository's issue. HTML character references render literally (`&#35;12` stays
  `&#35;12`), so no entity can spell out a mention or a reference. Mentions and references
  inside real code spans and blocks are left as written. A backtick without a partner on its
  line is escaped, so a code span cannot open on one line and close on another.
- **A sanitized block never follows a label on the same line.** `labelled()` writes
  `**Why it matters:** text` only when the text is one plain line; a list or a code block gets
  its own paragraph under `**Why it matters**`. A fence placed mid-line is not a fence: its body
  would render as live markdown and its closing line would open a new block that swallows
  `</details>`. The same rule holds for the verifier line, teaching-mode hints and the fix
  preview's title (which is collapsed to one line).
- **No setext headings.** A line of only `=` or only `-` under a text line (or first in a
  block, since the caller may place the block under its own line) is backslash-escaped, so a
  model line followed by `===` or `---` stays a paragraph. A `---` after a blank line is still
  a rule.
- **Fence info strings** are vetted: `fence()` keeps only a plain language word.
- **PR-derived text in our own lines** goes through `code_span()` (paths, keys) or `one_line()`
  (titles, reasons); in table cells every `|` is escaped whatever backslashes precede it
  (`escape_table_pipes()`), and newlines collapse to spaces.
- **Fix worker comments** (`src/ido/fixes/worker.py`): the "failed validation" reason is built
  from check details that carry model-chosen paths (`+++ b/<path>`), git stderr and parser
  messages, so it goes through `one_line(reason, 400)`; keys go through `code_span()`, the
  title through `one_line()`, and the patch sits in a backtick fence longer than any run in it.
- **Long backtick runs are shortened.** In evidence quotes, paths, titles (`one_line()`), the
  review-mode explanation, fix, verifier note and proof (both modes, summary links included) a run of more than 16 backticks becomes `` `×N `` (`shorten_backtick_runs()`),
  so a quote can never need a fence or span hundreds of characters long. Long paths are
  shortened from the start (`…/module.py`).
- **Never a hard slice.** The teaching comment is built within its 4,000-character budget
  (quotes shortened, then dropped, to fit). Any over-long body (review comment, summary) is
  cut by `_cap()`: the partial line is dropped, an open fence is closed, then the `<details>`
  blocks the layout itself opened are closed. Only a whole `<details>` / `</details>` line
  outside a fence counts (`layout_details_open()`), so a quoted `</details>` changes nothing.
  Limits: inline comment 4,000 characters, summary 12,000. A field cut through a code span is
  sanitized again, so what was inside the span (a mention, a tag) cannot turn live.
- A text line indented 4 spaces that would open a `~~~` fence once unindented gets its tilde
  escaped too: the block is stripped after sanitizing, which would remove that indent.
- `tests/unit/test_render_properties.py` checks all of this structurally: every untrusted field
  of the inline comment, the summary, the proof block, the teaching comment and the fix
  worker's comments (preview: keys, title, patch, check names and details; "no fix" and
  "failed validation": key and reason) is filled with
  hostile shapes (fence first, fence only, tilde, long, indented and unterminated fences,
  multi-line markdown, entities, setext underlines) and the body is parsed with markdown-it-py; the test fails on
  any live HTML other than our `<details>`/`<summary>`, any image or foreign link, any live
  mention, cross-reference or bare URL, and any unbalanced `<details>`.
  `tests/unit/test_comment_budget.py` adds a seeded random property test (150 cases, both
  modes): hostile quotes, paths, titles, explanations, hints, verifier notes and proof tests
  (backtick runs up to 301, `</details>`, tildes, mentions, references, links, HTML) must
  render safe and fit 4,000 characters. A 3,000-seed run found three more bugs, now fixed
  with regression tests: the teaching span cap paired backticks with a regex that disagreed
  with CommonMark, the indented-tilde fence above, and a bare `www.` left by a cut.
  `tests/unit/test_fence_fuzz.py` is a seeded property test over every untrusted field (path,
  title, quotes, explanation, fix/hint, verifier note, proof) in review mode, teaching mode
  and the teaching summary filter: 300 seeds in CI (`IDO_FENCE_FUZZ_SEEDS=3000` locally, 0
  failures). It found two leaks, now fixed with named regression tests: the teaching checker
  took a line starting with a code span (```` ```x``` is the API ````) for a fence opener (and
  a closer with text after it for a closer), so it paired that line with a real fence and
  left the block's body live; and a cut ending exactly on a closing fence left the fence open,
  to be closed by the next bare layout fence.

## Check run (APPROVAL P0-5)

One completed check run named **Ido** on the reviewed head commit, after the review is posted:

| Review | Title | Conclusion |
|---|---|---|
| nothing found | `Ido: no issues` | success |
| findings below the threshold | `Ido: 2 issues (1 high)` | neutral |
| a finding at or above the threshold | `Ido: 1 issue (1 critical)` | failure |

The check's summary has the severity counts, the policy and the receipt; each finding is an
annotation on its lines (`failure` at or above the threshold, `notice` for low, else `warning`;
at most 50).

| Setting | Default | Meaning |
|---|---|---|
| `IDO_CHECK_RUN_ENABLED` | `false` | create the check run |
| `IDO_CHECK_RUN_FAIL_ON` | `critical` | lowest severity that makes the check fail: `critical`, `high`, `medium`, `low` or `never` |

Needs the GitHub App permission **Checks: Read and write** (`docs/DEPLOY.md`). Check runs can only
be created with an App installation token: with a personal access token (`IDO_GITHUB_TOKEN`) or
without the permission GitHub answers 403. A refused or failed call never fails the review: any
error (GitHub, settings, a bug) is logged and audited as `check_run_failed` (`check_run_created`
on success). The posted review is committed before the check run is attempted, so a worker
retry finds it and never posts the review twice. To make Ido block
merges, mark the **Ido** check as required in the branch protection rules.

**After the proof job.** When the deferred proof job (`.ido.yml` `proof: true`) finishes, it
edits the **same** check run: the title becomes `Ido: N issues, M proven` (e.g. `Ido: 2 issues,
1 proven`) and the summary gets a first line `Proof tests: M of K proven.` The edit is one
`PATCH /check-runs/{id}` carrying only `output`: the check is never re-run or re-created, and
its conclusion is never changed (a `failure` stays a `failure`, even when 0 findings are
proven). The check run id is stored in `reviews.models["check_run"]` when it is created; a
review without a check run (feature off, the create call failed) gets no edit. The edit is
audited as `check_run_updated` or, on any error, `check_run_update_failed` (the proof job still
finishes and the check stays as first published). A re-run of the proof job sends nothing.

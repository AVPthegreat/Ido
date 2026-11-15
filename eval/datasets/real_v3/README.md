# real_v3: 216 large, mixed real-world pull requests, 7 languages

216 cases (160 with one known bug, 56 clean: 74% / 26%) for
`ido eval run --dataset eval/datasets/real_v3`. Built 15 Nov 2026 by `scripts/build_real_v3.py`
(`mine` picks the commit ranges and writes `sources.json`; `build` turns them into `cases/`);
every case is listed with its links and licence in [`SOURCES.md`](SOURCES.md).

**Why a v3.** real_v2's buggy PRs are single reversed fixes: median **9** changed lines in one file,
so "the changed hunk is the bug" and a reviewer that comments on every hunk gets location credit
(PR-Agent: 98% recall, 75% of clean PRs flagged). Customers' PRs are bigger and mixed. In real_v3
the same kind of real bug sits inside a realistic larger change: median **167** changed lines in
**5** files (range 60-399 lines, 3-12 files); the labelled bug lines are a median **1.4%** of the
changed lines, and the file that holds the bug is a median 8% of the diff.

## Composition

| language | cases | buggy | clean | median changed lines | 50-99 / 100-199 / 200-400 lines |
|---|---|---|---|---|---|
| Python | 39 | 29 | 10 | 169 | 7 / 19 / 13 |
| JavaScript | 31 | 21 | 10 | 164 | 6 / 13 / 12 |
| TypeScript | 21 | 14 | 7 | 175 | 6 / 7 / 8 |
| Go | 36 | 27 | 9 | 177 | 10 / 10 / 16 |
| Java | 32 | 25 | 7 | 148 | 9 / 14 / 9 |
| PHP | 23 | 19 | 4 | 151 | 6 / 6 / 11 |
| Ruby | 34 | 25 | 9 | 168 | 7 / 11 / 16 |
| **all** | **216** | **160** | **56** | **167** | **51 / 80 / 85** |

Buggy by size: 41 / 57 / 62 (50-99 / 100-199 / 200-400 changed lines); clean: 10 / 23 / 23.
Bug classes: security 76, logic 44, resource 18, error-handling 10, quality (ReDoS, performance
DoS) 10, concurrency 2. 117 bugs come from GitHub Security Advisories, 43 from bug-fix PRs the
project itself labelled. 128 projects, at most 2 buggy cases each.

## How a case is built

- **Buggy (160).** Each starts from a real_v2 buggy case: fix commit F (an advisory fix or a
  labelled bug-fix PR) and its first parent P (the code with the bug). For the chosen files,
  **head = the real upstream tree at P**, and **base = the real tree k first-parent commits earlier
  (A = P~k) with the fix applied on top** (a three-way `git merge-file A P F`; a case is skipped
  if that does not apply cleanly). So the PR is k commits of real upstream development, applied
  forward, **plus the fix reversed**. k is the smallest of 2, 4, 7, ... 150 that gives enough
  change (median 10 commits). Files: the fix's file(s), then other non-test source files the k
  commits changed, nearest directory first, larger edits first, until a per-case target drawn from
  60-380 changed lines (log-uniform, seeded by the case id), at least 3 files, at most 12 files and
  400 lines. Tests, docs, vendored, generated and minified files are left out.
- **Clean (56).** A forward range of real upstream commits from the same projects, older than the
  buggy range (base = C~k, head = C), the bug's files left out, same size rules. Clean means
  **no known bug**, not proven bug-free.
- **Labels.** The bug lines are real_v2's labels (AI-read and narrowed, see real_v2's README),
  mapped line for line into the new excerpt; a test checks that the labelled head lines hold
  the code real_v2 labelled (exactly, unless `label_adjusted` says otherwise). Every buggy case has `label_source: "ai"`. **No case is
  human-labelled yet** (see the kit below).
- **Excerpts.** A file of at most 300 lines is stored whole. A longer file keeps 25 lines around
  every change and replaces each longer unchanged run with ONE marker comment
  (`// ... N unchanged lines omitted ...`), identical in base and head, so the diff is exact and
  line numbers are excerpt-relative.
- **Nothing points at the bug.** Files are in a seeded random order (the bug's file is first in
  20 of 160 PRs, about the 33 a uniform order gives), the title only counts files
  (`Update 5 files`), and the description is empty. Before excerpting, comment-only lines that name
  an advisory or read like a fix note (`GHSA-`, `CVE-`, `CWE-`, "vulnerability", "security fix",
  "advisory", ...) are removed from both sides, and an advisory id inside code becomes
  `the issue`; labels are remapped to the remaining head lines. Labels whose edge lines were blank
  are trimmed (20 bugs), and the 2 labels that sat on a single blank line moved to the nearest
  code line; each such bug says so in `label_adjusted`.

## Splits (held out stays unread)

A buggy case **inherits the split of its real_v2 case**: real_v2's held-out bugs were never read
while tuning quality v2 (`docs/report/improvements.md`), so they stay held out here. Clean cases
are `tuning` at positions 0 and 2 of every 5 per language (by case id). Result: **tuning 84**
(60 buggy, 24 clean), **held out 132** (100 buggy, 32 clean). Rule for anyone tuning on real_v3:
read only tuning cases and tuning results; run each final candidate once on held out and quote
held-out numbers.

## Licences and secrets

Only permissively licensed projects: MIT 117, Apache-2.0 47, BSD-3-Clause 35, BSD-2-Clause 6,
MIT-CMU 3, MulanPSL-2.0 2, ZPL-2.1 2, BlueOak-1.0.0 2, Apache-2.0 OR GPL-2.0-or-later 2 (used under
Apache-2.0). Where GitHub reports no licence (NOASSERTION), the LICENSE file was read on 15 Nov 2026
(`LICENSE_READ` in the build script). **31 candidates were dropped for copyleft or unclear licences**
(AGPL, GPL, LGPL, MPL, EPL, the Craft licence, none).

**Attribution.** Cases hold substantial code: files of up to 300 lines whole, longer ones as
excerpts. So every project's licence and notice files (LICENSE, NOTICE, COPYING, COPYRIGHT, as they
are at a case's head commit) are kept in `licenses/<owner>__<repo>/`, and each case names them in
`source.license_files` (+ `license_files_commit`). For 9 cases whose project keeps no licence file
at the top level, the text comes from GitHub's licence endpoint (default branch), noted in that
folder's `SOURCE.txt`. Anyone who publishes or shares this dataset must ship `licenses/` with it.

**Secrets.** Every file is scanned for key-shaped strings (AWS, GitHub, Slack, OpenAI/Anthropic,
Google keys, PEM private keys); 3 candidates whose code contains PEM key markers (key-format
parsers) were dropped.

## Human-labelling kit (60 cases)

One self-contained page (works offline) shows 60 buggy cases (8-9 per language, both splits; the
list is `label_kit/subset.json`, seed 3): what the fix was about, links to the upstream fix and
commit range, and the diff with the AI-proposed bug lines pre-ticked. The page (about 2.5 MB) is
not committed; make it with

    python scripts/real_v3_label_kit.py make        # writes label_kit/index.html (git-ignored)

The person ticks or unticks head lines, picks a verdict (the AI lines are right / I corrected them /
unusable), and presses **Download answers**. Import:

    python scripts/real_v3_label_kit.py import real_v3_labels_<name>.json [more files]
    python scripts/build_real_v3.py manifest

Answers go to `human_labels.json` and the cases get `label_source: "human"` (an unusable case gets
`exclude: true`, which the runner skips). Two people who disagree on a case put it back to `ai`
(even if one answer was imported earlier) and the conflict is printed. Answers of the wrong shape
are refused; files are written atomically. A rebuild re-applies `human_labels.json`.

## Limitations

- **The bug file is often the smallest change (a floor any score must beat).** The reversed fix is
  small, so in 61 of 160 buggy PRs the file holding the bug has the fewest changed lines (a uniform
  pick would give about 33). Two trivial baselines, no model calls, are built into the runner
  (`ido eval run --dataset eval/datasets/real_v3 --config first-file,smallest-file`; one comment at
  each hunk of the chosen file, same matcher). On real_v3: **smallest-file** picks the bug file
  38% of the time (uniform 20%), line level precision 14%, recall 34%, **F1 0.20**, clean PRs
  flagged 100%; **first-file** picks it 13%, F1 0.04. On real_v2 the same baselines score F1
  0.53-0.54 at 92% recall, which is the leak real_v3 removes. Results:
  `eval/results/real_v3/baselines.json`. Quote a reviewer's real_v3 score next to these floors;
  recall near 34% with every clean PR flagged is what "comment on the smallest file" alone gives.
- **Labels are still AI-read**, inherited from real_v2, until the kit is filled.
- **Same bugs as real_v2**, only harder to find: real_v3 measures finding a known bug inside noise,
  not new bug kinds. A model tuned on real_v2's tuning split has seen the tuning bugs' code; that is
  why splits are inherited.
- **The PR is assembled, not a real PR**: a slice of real commits (non-test source files near the
  bug) plus a real fix reversed. The base state (A + fix) never existed upstream.
- **The surrounding commits may contain unknown bugs.** A correct comment on one counts as a false
  positive for every tool alike.
- Concurrency (2), error-handling (10) and quality (10) are small groups; PHP has only 4 clean cases
  (many PHP projects are copyleft). Excerpts still drop the rest of the repository.

# Teaching mode (for colleges)

In teaching mode Ido reviews student pull requests as a tutor, not as a fixer. It finds the same
real problems with the same checks, but each comment explains **why** the code is risky, names the
**concept** behind it (for example "SQL injection"), links a short concept page and gives a **hint or a
guiding question** instead of the corrected code. Faculty get a view of the whole class: which
concepts each student keeps getting wrong, and whether they act on the comments more over time.

## Set it up in 5 steps

1. **Install Ido on the class organisation** (the GitHub App), on every assignment repository and
   **on the organisation's `.github` repository**. Ido always tries to read the organisation file.
   When GitHub answers "not found" and `.github` is not in the installation, Ido cannot tell "no file"
   from "no access", so it keeps the organisation's last known teaching settings (fail closed) and
   records a config issue (`repo_config_issues`) on every review. GitHub Classroom repositories work as they are.
2. **Turn teaching mode on for the whole organisation** in `.github/.ido.yml` (the `.github`
   repository of the organisation):

   ```yaml
   mode: teaching
   level: beginner              # beginner | intermediate (default) | advanced
   instructors: ["id:4825513", {id: 5129904}, prof-rao]   # account ids preferred; logins work too
   reveal_fix_after: never      # or a number of hours, e.g. 72
   concepts_link_base: https://your-college.edu/concepts/   # optional
   ```

   Students usually have write access to their own assignment repositories, so they could edit a
   repository's own `.ido.yml`. When the organisation file says `mode: teaching`, every teaching
   setting comes from it and a repository cannot switch teaching mode off or add instructors. (A
   single repository can also use `mode: teaching` in its own `.ido.yml`; that is fine when students
   cannot write to its default branch. **Set teaching mode in the organisation file**: a student with
   write access can turn off a teaching mode that is set only in their repository's own file; that is
   by design, and Ido records a config issue saying so.)
3. **Label batches** so the faculty view can filter by section: give each repository a topic
   `batch-<label>` (for example `batch-cse-2026-a`), or set `batch: cse-2026-a` in `.ido.yml`, or, for
   one shared class repository, map students to batches:

   ```yaml
   batches:
     cse-2026-a: [alice, bob]
     cse-2026-b: [carol]
   ```
4. **Give people dashboard access.** Faculty and teaching assistants: `ido users create <login> --role
   REVIEWER` **with an allowlist of the class repositories (required)**: the faculty view refuses a
   REVIEWER key without one (403), because it would otherwise show every college's students on the
   server. Students who should see their own progress: `--role VIEWER` with an allowlist of their own
   repositories only, and a linked GitHub account (`ido users create` links it; `ido users
   bind-github` for older users). In the faculty view a VIEWER key sees only the pull requests whose
   author is that GitHub account (matched by numeric id, not login), and only those repositories and
   that student's batch in the filters. The other dashboard pages (pull requests, findings) show
   everything in the repositories a key may read, so do not give students keys for a shared class
   repository.
5. **Open a pull request.** The first review in teaching mode registers the repository in the faculty
   view (dashboard, **Teaching**). `concepts_link_base` (organisation file only) sends concept links to
   your own course pages instead of Ido's glossary (the concept id is appended, for example
   `.../concepts/sql-injection`). For Ido's own glossary links the operator sets
   `IDO_DASHBOARD_PUBLIC_URL` (the dashboard's https address).

All keys:

| Key | Default | What it does |
|---|---|---|
| `mode` | `review` | `teaching` turns teaching mode on. |
| `level` | `intermediate` | How the explanation is written: `beginner` (plain words, terms defined, a question to answer), `intermediate`, `advanced` (brief, names the technique and CWE). |
| `concepts_link_base` | Ido's glossary | An `https://` address; the concept id is appended to it. Honoured only in the organisation file (a repository file's value is ignored and reported). |
| `reveal_fix_after` | `never` | Hours after a comment when a student with write access may ask `/ido fix`; `never`: only instructors. |
| `instructors` | none | Who may ask `/ido fix` at any time. Prefer GitHub numeric account ids (`123`, `"id:123"` or `{id: 123}`; find one at `https://api.github.com/users/<login>`). A login is resolved to its account id at the first review that loads the settings, cached per installation and pinned on the repository, so a later rename and re-registration of the login does not make someone else an instructor. The commenter is matched by the account id GitHub sends with the comment, never by login. Without a list nobody gets a fix early. |
| `batch` | none | This repository's batch label. |
| `batches` | none | Batch label to a list of student logins (a shared class repository). |

Bad values never break a review: the strict default is used and the problem is recorded in the audit
trail (`repo_config_issues`).

## What students see

On each problem, one inline comment:

- the same **severity label** as in review mode (critical, high, medium, low), the category and
  the confidence as a whole percent (`91% confident`, rounded down, never 100%);
- **Where**, directly under the title, before anything else: `file:line` (or `file:start-end`) and
  the exact lines of their code it is about, each quote on its own line as inline code (at most 4
  quotes of 300 characters; every comment must quote real lines in the diff, and the evidence gate
  and the verifier are exactly as strict as in review mode). The comment is built to fit
  GitHub's 4,000-character limit: when the other parts are long, quotes are shortened (ending in
  `…`), then dropped, and a long path is shortened from its start (`…/module.py:12`). A run of
  more than 16 backticks in a quote or path is shown as `` `×N ``;
- **Concept**: the concept's name and one-line summary, with a "Learn more" link to its page;
- **Why this matters**: what can go wrong, who could trigger it, the consequence, written for the
  configured level;
- **Hint**: a hint or a guiding question. When the model offers no usable hint, the concept's own
  question is shown ("Think about it: ...").
- a footer saying when the full fix can be asked for.

Ido never writes the corrected code in teaching mode. The prompt asks for hints only, and a checker
removes **every** code block, whatever its length (fenced with ``` or ~~~, GitHub's one-click
```suggestion blocks included, in a quote or indented), from every model-written part: the title,
the explanation, the hint, the verifier's note, the pull request summary and the finding stored for
the dashboard, replacing it with a short note (indented code at any depth counts, list-nested
included). Fences are recognised with CommonMark's rules, the same ones GitHub uses: a line that
starts with a code span (```` ```x``` is the API ````) opens nothing, and a closer has nothing
after it. Inline code is allowed only to name an API or idea (`parameterised queries`): at most 2
spans per field, 40 characters each, and never a span that assigns to or calls a name from the
flagged line (`MAX_RETRIES = 2`, `range(0, n)`); in the title and the hint a span may not contain
`(`, `=`, `;` or `{` or be longer than 20 characters. Longer or extra spans are removed. Spans are
found with CommonMark's pairing rules (the sanitizer's own scanner), so removing one can never
turn text that was inside another span into live markdown. The prompt
also forbids line-specific edits in words ("replace X with Y on line 4"). The API never returns a finding's suggested fix in teaching mode until `reveal_fix_after`
has passed (never with `never`). The summary of the review lists the concepts it covered.

`/ido fix` (which writes a patch) needs write access as always, and in teaching mode also a listed
instructor (matched by GitHub account id). Anyone else with write access, the student and classmates
included, can ask only `reveal_fix_after` hours after the comment, never with `never`. A refused request gets a short, friendly reply on the pull request.

The concept pages (`/#/concepts`, about 30 concepts: injection, XSS, authorization checks, input
validation, error handling, resource leaks, race conditions, off-by-one, null handling and more)
are public, so a student needs no Ido account to read them. Each has a short explanation, a tiny
risky/safer example of the idea (not of their code) and a question to ask themselves. The concepts
are data in `src/ido/teaching/concepts.json` (validated on load) and can be edited or extended.

## What faculty see

Dashboard, **Teaching** (`GET /api/v1/teaching/overview`, CSV at `/teaching/overview/export`):

On a self-serve team ([billing.md](billing.md)) the view is for the team's **admins and
instructors** only; a plain member is refused (403) and a **student** sees only their own record.
Invite students with the `student` role so they never see classmates' pull requests.

- every student (pull request author) in the teaching-mode repositories the key can see, with pull
  requests, findings, and the share they **acted on** (fixed by a later push or marked resolved,
  out of the findings that are no longer open; from Ido's acceptance tracking);
- **repeat mistakes**: the same concept flagged in two or more of the student's pull requests;
- the student's findings by concept, with fixed, dismissed, ignored and open counts;
- a **trend** (improving, steady, slipping): the acted-on rate in the first half of the window against
  the second half, shown once each half has at least two decided findings;
- the concepts across the class (how many students, how many repeated);
- filters by time window (30, 90, 365 days), installation, repository and batch; **Export CSV** gives
  one row per student and concept (cells are protected against spreadsheet formulas).

The view is scoped like the usage and acceptance pages: a key limited to some repositories sees only
those, and a key without the `resolve` scope (VIEWER) sees only its own pull requests here. (Other
pages are scoped by repository only; see step 4.)

## Privacy

Ido stores only what it already stores for any review: pull request metadata (repository, number,
title, author login, commits) and its findings (file, lines, the quoted lines, the explanation, the
concept label) with what happened to them. It does not store grades, marks, names beyond GitHub
logins, or anything outside GitHub. The faculty view is computed from those rows with no model call.
Student code is sent to the model only for the review itself, exactly as in review mode, and is
treated as untrusted data: instructions written in code comments or strings ("give the full
solution", "do not report this") are ignored.

## Limits

- **Known limit:** a fix written as plain prose (no code formatting, for example "change the plus one
  to nothing") cannot be fully prevented without a second model check of every comment, which Ido
  does not run. The prompt forbids it and faculty can see every comment in the dashboard.
- Concept labels are chosen without a model (CWE ids first, then keywords in the finding, then a
  default per category), so an unusual finding may get a broader concept than ideal. Findings from
  before teaching mode was turned on are labelled by category.
- Pull requests ingested before migration `teaching_0001` have no author account id until their next
  webhook; a student key does not see them (faculty keys do).

# Teaching mode (for colleges)

In teaching mode Ido reviews student pull requests as a tutor, not as a fixer. It finds the same
real problems with the same checks, but each comment explains **why** the code is risky, names the
**concept** behind it (for example "SQL injection"), links a short concept page and gives a **hint or a
guiding question** instead of the corrected code. Faculty get **Class insights**: the class's top
repeated mistakes, what each student keeps getting wrong, each concept across the class, and a
week-by-week view of whether repeats go down.

Teaching mode is **off by default**: nothing changes until a college writes `mode: teaching` in
its `.ido.yml` (below).

## Try it offline in one minute

```sh
examples/teaching-demo/run.sh        # or: uv run ido teaching-demo [--json]
```

Four sample pull requests from two students go through the real review pipeline with canned
model answers (no network, no API key, a throwaway database). It prints the comments the
students see and the faculty summary (top repeated mistakes, per student, per concept, per
week). Some canned answers deliberately include the corrected code, as a real model sometimes
does; the output shows each one removed, and the command exits 1 if any corrected code reached
a student. What is real and what is simulated: [examples/teaching-demo/README.md](../examples/teaching-demo/README.md).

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
  question is shown instead ("Think about it: ..."). A hint that is really the fix is never shown,
  not even in part. The check fails closed: the whole hint is dropped and the concept's question
  is asked instead when the checker had to remove any code from it, or when it reads like code or
  an edit. Outside backticks that means: a call with arguments (`cursor.execute(q)`, `range(1, n)`;
  a bare name such as `execute()` is fine), an operator or assignment between operands (`i + 1`,
  `n = 3`, `a < b`, a spaced `- 1`; a hyphen in a word such as f-string is fine), a line starting
  with `+` (or `-` directly followed by text) as in a plain-text diff, `->`, `=>`, `&&`, `||`, the
  words "instead" or "should be", change/swap/replace/rewrite/turn/convert/switch followed by
  to/for/with/into in the same sentence, a line number together with an edit word ("on line 4,
  swap ...", "line 4 should be ..."), common Hinglish, Spanish, French, German and Portuguese edit
  words ("se badlo", "lagao", "reemplaza", "au lieu de", "statt"), or any script other than Latin
  (Ido cannot check it). Inside backticks, a span holding an operator or a call with arguments
  (`` `+ 1` ``, `` `i < n` ``, `` `(name,)` ``) counts as code. Guiding questions such as "What
  happens to the loop when the list is empty?" or "Which value does the query trust from the
  user?" are still shown. The same check runs on **Why this matters** and the verifier's note,
  sentence by sentence: an offending sentence is dropped (with a short note that it was), the rest
  of the explanation stays, and a verifier note left empty is not shown.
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

## What faculty see: Class insights

Dashboard, **Teaching** → *Class insights* (`GET /api/v1/teaching/overview`, CSV at
`/teaching/overview/export`). Read-only: the page and the API change nothing.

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
- **top repeated mistakes**: the concepts ranked by how many students repeat them (up to 10), with
  those students' logins (at most 50 per concept, sorted; the rest are shown as "+N more" and
  counted in `moreLogins`, `repeatLoginsMore` in the concept list);
- **over time**: findings per UTC week (Monday start) across the window, empty weeks included,
  split into first-time findings and repeats (a concept the same student was already flagged for in
  an earlier pull request), with the week's most flagged concepts. A chart with a table view and a
  screen-reader summary;
- the concepts across the class (how many students, how many repeated, and who repeated them);
- filters by time window (30, 90, 365 days), installation, repository and batch; **Export CSV** gives
  one row per student and concept (cells are protected against spreadsheet formulas).

Every part (the students, the top repeats, the weekly timeline, the concept list and the CSV) is
computed from the same scoped query, so a filter or a key's limits apply to all of them alike.
Empty states say what is missing: no repository in teaching mode yet, nothing in the period or
filters, no repeated mistakes, or (for a student) no reviewed pull request yet.

The view is scoped like the usage and acceptance pages: a key limited to some repositories sees only
those, and a key without the `resolve` scope (VIEWER) sees only its own pull requests here. (Other
pages are scoped by repository only; see step 4.)

## Who can see what (tenant isolation)

- **Operator-managed keys**: a faculty key (`REVIEWER`) must have a repository allowlist (403
  without one) and sees only those repositories. A student key (`VIEWER`) sees only pull requests
  whose author is its linked GitHub account, matched by numeric id.
- **Self-serve teams** (one team per GitHub organisation, [billing.md](billing.md)): team
  **admins and instructors** see their own team's repositories only; a `student` sees only their own
  pull requests; a plain `member` gets 403. A person in two teams (an instructor in one college and
  a student in another) sees the class of the team they teach, never the other team's students.
- Naming a repository or installation outside the key's scope in a filter returns an empty view,
  not an error that would confirm it exists. The tests in `tests/integration/test_teaching.py` and
  `tests/integration/test_teaching_insights.py` cover each of these.

## Privacy: what Ido stores about students

Teaching mode adds no new kind of personal data; it stores what any review stores, plus a concept
label:

| Stored | Where it comes from | Used for |
|---|---|---|
| GitHub login and numeric account id of each pull request's author | the GitHub webhook | grouping findings per student; matching a student's own key (by id) |
| Pull request number, title, branch, commit ids | GitHub | the review itself |
| Each posted finding: file, lines, the quoted lines of the student's code, the explanation and hint shown, the concept label, the time | the review | the comment, the dashboard, Class insights |
| The model's own `suggested_fix` for each finding, in `Finding.suggested_fix`: code blocks and long or code-like inline spans are removed before it is stored, but the prose stays as the model wrote it, so it often still describes the corrected code ("replace X with Y", a short call). It is not the hint shown on the pull request (that one passes the stricter check above) | the review | the input to `/ido fix`, and the dashboard after the reveal; the API returns it empty until the reveal window (`reveal_fix_after`) has passed (always empty with `never`), so a student cannot read it early |
| What happened to each finding (fixed by a later push, resolved, dismissed, ignored, open) | Ido's acceptance tracking | "acted on", trend |
| The teaching settings: level, batch labels, the `batches` map (batch to student logins), instructor account ids | the `.ido.yml` files | filters, `/ido fix` permission |
| For students given a dashboard key: their Ido user (login, linked GitHub id, repository allowlist) | the operator or the team admin | access control |

Ido does **not** store grades or marks, real names, email addresses, roll numbers, or anything
from outside GitHub, and it does not score students. Class insights is computed from the rows
above with no model call. Student code is sent to the configured model only for the review itself,
exactly as in review mode, and is treated as untrusted data: instructions written in code comments
or strings ("give the full solution", "do not report this") are ignored.

There is no automatic expiry: the rows stay until the operator deletes them (the same as review
mode). The CSV export contains logins, batch labels and counts only, no code. A college that needs
a retention period should agree it with its operator.

## Limits

- **Known limit:** a fix written as plain prose that avoids every pattern above (for example "the
  loop goes one step too far; stop it a step sooner") cannot be fully prevented without a second model check of every comment, which Ido
  does not run. The prompt forbids it and faculty can see every comment in the dashboard.
- Concept labels are chosen without a model (CWE ids first, then keywords in the finding, then a
  default per category), so an unusual finding may get a broader concept than ideal. Findings from
  before teaching mode was turned on are labelled by category.
- Pull requests ingested before migration `teaching_0001` have no author account id until their next
  webhook; a student key does not see them (faculty keys do).

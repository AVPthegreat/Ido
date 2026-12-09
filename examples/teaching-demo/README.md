# Teaching mode showcase (offline)

Four pull requests from two students on a first-year course repository, reviewed by
Ido in teaching mode. One command runs them through the real review pipeline with
**canned model answers** (no network, no API key, a throwaway sqlite database) and
prints:

1. **What the student sees**: the inline comments Ido posts. Each names the concept,
   explains why it matters and gives a hint or a guiding question, never the fix.
2. **What faculty see**: the same aggregation the dashboard's *Class insights* page
   shows: top repeated mistakes, each student's concepts, the class's concepts and a
   week-by-week timeline.

```sh
examples/teaching-demo/run.sh            # or: uv run ido teaching-demo
examples/teaching-demo/run.sh --json     # the raw comments and faculty data
```

(`UV=/path/to/uv examples/teaching-demo/run.sh` if `uv` is not on your PATH.)

## What is in the sample

| File | Student | What the canned model found |
|---|---|---|
| `prs/01-asha-student-lookup.json` | demo-student-asha | SQL built from user text; an off-by-one loop |
| `prs/02-ravi-grade-report.json` | demo-student-ravi | a file never closed; a bare `except` |
| `prs/03-asha-course-search.json` | demo-student-asha | SQL built from user text **again** (a repeat) |
| `prs/04-ravi-attendance.json` | demo-student-ravi | a file never closed **again** (a repeat) |

`.ido.yml` holds the teaching settings (`mode: teaching`, `level: beginner`,
`reveal_fix_after: never`).

Some canned answers deliberately **disobey** the "hint, not the fix" instruction, as a
real model sometimes does: a fenced corrected version in the explanation (PR 11), a
one-click ```` ```suggestion ```` block as the hint (PR 11), and a hint that spells the
edit out with the corrected call inline (PR 14). The output shows each one removed:
a short note replaces the code block, and a hint that tried to carry the fix is
replaced by the concept's own guiding question. The last line of the output checks
that no corrected code from the canned answers reached a student comment; the
command exits 1 if any did.

## What is real and what is simulated

Real: diff parsing, the evidence gate (every comment quotes real lines of the diff),
the teaching prompt, the no-full-fix checker, the comment layout, the concept labels,
storage, and the faculty aggregation (`ido.teaching.faculty.faculty_overview`, the
code behind `GET /api/v1/teaching/overview`).

Simulated: the model's answers (`model_answer`), the GitHub API (a fake that records
the posted review), the dates (`days_ago` back-dates each review so the timeline has
weeks to show) and what each student did afterwards (`later`: `fixed` or `ignored`
per finding, so "acted on" has data).

To add a pull request, copy one JSON file: `diff` is a `git diff`, and every
`evidence` line must be a line the diff adds (otherwise the gate rejects the finding,
exactly as in production).

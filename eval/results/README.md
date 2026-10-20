# eval/results/ — the git-tracked trend line

Every `ido eval run` writes a dated pair here: `.md` (human-readable) and
`.json` (full findings snapshots). These are committed — the diff between
reports IS the project's quality history.

Conventions:
- `*-tiny-simulated.*` = oracle machinery runs. NEVER compare against real
  runs; they prove plumbing, not quality.
- `*-tiny-run.*` = real-model runs. Compare across reports only when
  model + prompt version + thresholds match except the one change under test
  (the config hash and PROMPT_VERSION in each report say what that is).
- Medians over `--runs 3` are the honest headline; single-run files are
  exploratory.

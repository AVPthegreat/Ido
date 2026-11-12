# Static analysis layer: Semgrep + CodeQL + static/LLM fusion (lane `static`)

## What was built
- `src/ido/static_analysis/`: the spec's `StaticAnalyzer` (`run_semgrep(files)`, `run_codeql(files)`, `normalize_findings(raw)`), a safe workspace, SARIF and Semgrep-JSON normalisers, fusion with the LLM findings, and the pipeline stage.
- **Semgrep 1.180.0** (pinned) runs as a subprocess on the PR head's changed files with Ido's own curated rules (`rules/*.yml`, 35 rules): SQL injection, OS command injection, path traversal, XSS, code injection (eval), unsafe deserialisation, SSRF, disabled TLS checks and Flask debug for **Python, JavaScript/TypeScript, Java, Go**, plus hardcoded secrets (AWS, GitHub, Slack, Stripe, sk-style LLM keys, Google, private keys, password/API-key literals). Every rule carries CWE and OWASP metadata. Registry packs can be added with `IDO_SEMGREP_EXTRA_CONFIGS`.
- **CodeQL 2.27.3** (pinned bundle) builds a database per language (Python and JavaScript/TypeScript, no build step), runs the `security-extended` suite and parses SARIF, keeping the **dataflow path** as evidence ("Dataflow: line 3 -> line 10 (request) -> ... -> line 13"). It is opt-in (`IDO_CODEQL_ENABLED=true`) because it is heavy.
- Results are normalised into one model (tool, tool version, rule id, severity, CWE, file/lines, message, evidence), then placed against the diff: **reportable** = anchored in a changed hunk and caused by the PR (the reported lines, or a CodeQL dataflow step, touch a `+` line). Findings elsewhere in touched files are stored and counted in the summary but never posted inline.
- **Fusion** (`fusion.py`) follows the spec's Deterministic Reconciliation Formula: cluster on file + line range ±2; a static finding and an LLM finding of the same vulnerability class (CWE family, or same category with a similar claim) become **one** comment. The static finding keeps its severity, title and rule id; the agent's narrative and fix are appended. Provenance is recorded and shown: "Found by Semgrep (`rule`, CWE-89) + CodeQL (`py/sql-injection`, CWE-89) + Security agent". Static findings are authoritative: they pass G0's anchor checks but skip the LLM confidence floor, the G2 verifier and the judge. Provenance is set only by code, so a model cannot claim to be a static tool.
- The LLM agents get the static results as context (an untrusted-data block in every agent prompt).
- Storage: new table `static_findings` (migration `static_0001`, `down_revision = 0005`), every placed result per run, linked to the posted finding. Tool versions are recorded per finding (`findings.evidence.provenance.static[].tool_version`) and per review (`reviews.models.static`). Audit events: `static_analysis_completed` (and `STATIC_ANALYSIS_FAILED` when a tool fails).
- Safety: tools get a clean environment (Ido's secrets are never inherited), a hard timeout with whole-process-group kill, and parse only (nothing from the PR is executed). PR file names are untrusted: `../`, absolute and `.git/` paths are refused. Secret matches are never stored or echoed. Evidence quotes in comments are now sanitised.
- Failure isolation: a missing binary, crash, garbage output or timeout yields a tool status (`unavailable` / `failed` / `timeout`) and the review continues with the LLM agents; the summary says so.
- Docker image installs the pinned Semgrep in its own venv; CI installs it too, so the Semgrep tests run in CI. `ido review-local` now feeds head contents to the static stage, so the offline demo shows real Semgrep findings.

## Spec mapping
BR-003 / TR-004 (static analysis integration, Must) · PRD MVP items 3 (Semgrep + CodeQL) and 5 (aggregation and dedup across agents and static tools) · TRD "Semgrep + CodeQL ... authoritative for known vulnerability classes" · data model `static_findings` · LLD `StaticAnalyzer` interface and Deterministic Reconciliation Formula · Standard Errors `STATIC_ANALYSIS_FAILED` · NFR "static-tool versions recorded per finding", "timeouts for static-tool calls", "no arbitrary code execution" · tests TEST-003, TEST-004, TEST-006.

## Test evidence (12 Nov 2026, aarch64, 4 cores)
- `pytest`: **255 passed** (213 existing + 42 new), including the 3 slow CodeQL tests run locally with the real CLI. Without Semgrep/CodeQL installed: 241 passed, 14 skipped. ruff format/lint and mypy clean.
- Fixture repos (`tests/fixtures/static/`): Python SQLi, Python path traversal + XSS, Express XSS + SQLi, Java JDBC SQLi, Go path traversal, generated hardcoded secrets, and a clean control. Semgrep finds each planted bug on the exact line and nothing in the clean file; CodeQL finds `py/sql-injection`, `py/path-injection`, `py/reflective-xss`, `js/reflected-xss`, `js/sql-injection` with dataflow evidence.
- Pipeline tests: single and multi pipelines post the static findings; Semgrep + LLM (and Semgrep + CodeQL + LLM) on one SQLi line give one comment with all sources; a missing Semgrep still posts the LLM review with `STATIC_ANALYSIS_FAILED` audited; a clean PR posts a clean review.
- Timings: Semgrep 2-4 s per PR. CodeQL 13 s (Python) and 28 s (JavaScript) per language on the fixtures.
- Migration `static_0001` applied, downgraded and re-applied on Postgres 16; no model/migration drift.

## Limitations (honest)
- CodeQL covers Python and JS/TS only (Java and Go are covered by Semgrep rules); its database holds only the PR's changed files, so dataflow through unchanged files is missed. With both languages it can exceed the spec's 30 s static SLA, hence opt-in.
- Spec TEST-010 (LLM unavailable, static findings still posted) needs the pipeline to catch LLM errors: left to lane `core`. The diff-size overflow rule ("static only + notice") is not implemented here either.
- The agent prompts do not yet tell the model about the static block explicitly (the block explains itself); lane `core` owns the prompts.
- Files are fetched one GitHub API call each (capped at `IDO_MAX_FILES`); no per-SHA cache yet.

## Integration update (12 Nov 2026, branch `ido/integration`)

- `static_0001` now chains after `core_0001` (one migration line).
- TEST-010 is closed: when the LLM is down, the static findings are still posted with a labelled
  "static analysis only" note (`tests/integration/test_degrade_gaps.py`).
- The diff-size overflow rule is built: over 1,000 changed lines or 20 files (lockfiles and vendored
  files not counted) the agents are skipped and the review is static analysis only, with a note.
- The reviewer and specialist prompts (now v2) have a "Static-analysis evidence" section that tells
  the model how to use the static block; the block itself no longer carries instructions (it is
  untrusted data).
- The built-in `sql-concat` signal no longer fires on parameterised `%s` / `?` queries.
- The dashboard shows static provenance from `evidence.provenance` (tool, rule, CWE, every
  contributor after fusion, and "merged into" on folded agent findings).
- The benchmark's `static` configuration is now the pipeline in static-only mode (Semgrep through
  fusion and placement); the old regex scanner is the separate `signals` configuration.

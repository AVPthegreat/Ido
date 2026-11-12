Tiny, deliberately vulnerable fixture "repos" for the static-analysis tests
(tests/integration/test_static_tools.py). Each folder is a PR head: the tests
turn every file into an "added" PR file, run Semgrep (and CodeQL when
enabled) over it and check the planted bug is reported on the right line.
The hardcoded-secret fixture is generated inside the test (by string
concatenation), so no secret-shaped literal is ever committed here.
Never deploy this code.

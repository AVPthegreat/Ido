# Proof fixture repos (ido.proof tests)

Tiny repositories with ONE planted bug each. `head/` is the PR head (buggy),
`fixed/` is the same repository with the bug fixed. The proof tests feed
`head/` to Ido as the PR head through FakeGitHubClient, script the FakeLLM to
return the test in `proof_case.*`, and check that the test FAILS on `head/`
(the finding is PROVEN) and PASSES on `fixed/`.

- `py_shop`: `refundable()` returns `max(requested, remaining)` instead of
  `min(...)`, so a refund can exceed what is left of the charge.
- `js_cart`: `totalCents()` applies a percent discount as `/ 10` instead of
  `/ 100`.

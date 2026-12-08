"""Proof-carrying findings (APPROVAL P0-1, docs/proof.md).

For each high/critical finding a review posts, Ido asks the model for one
small failing test (pytest / node:test), runs it in a locked sandbox against
the PR head, and marks the finding PROVEN when the test fails with the bug's
exception. Off by default: IDO_PROOF_ENABLED and `.ido.yml proof: true`.

  agent.py     the ProofAgent call and draft checks
  sandbox.py   jail (Landlock + seccomp + rlimits) and docker backends
  _jail.py     the stdlib-only helper that locks a process down, then execs
  runners.py   per-language placement, commands and verdicts
  snapshot.py  the read-only repository copy at the PR head
  stage.py     the pipeline stage (caps, persistence, audit)
"""

"""The focused model pass of the money and data-loss guard.

The line rules catch the patterns that are reliable. The rest needs judgement,
so when the guard is on and the PR touches money or schema code:

- multi pipeline: a sixth specialist, role "money", runs with `MONEY_FOCUS`
  (on the security agent's model; one extra call, only on relevant PRs)
- single pipeline: the reviewer prompt gets the `money_addendum` checklist
  (no extra call)

Its findings go through G0, the verifier and the judge like any other agent's;
nothing here bypasses the gate.
"""

from __future__ import annotations

from ido.llm.prompts import load_prompt

ROLE = "money"

MONEY_FOCUS = (
    "Money and data loss only. Payment webhooks (Razorpay, Stripe, PayPal) that "
    "trust the body without a signature check, or grant goods twice because the "
    "event id is never stored or checked; double charges (a charge, payout or "
    "transfer retried without an idempotency key, a balance/stock/seat count "
    "updated by read-modify-write without a row lock or atomic UPDATE, two money "
    "writes that must succeed together but are not in one transaction); floats "
    "or wrong rounding for money, mixed currencies or minor/major units "
    "(paise vs rupees); refunds above the paid amount or without an ownership "
    "check; money or admin endpoints without authentication; migrations that "
    "drop or rename a column or table, narrow a type, delete rows, or add NOT "
    "NULL without a default on an existing table. Report the exact line and the "
    "money or data consequence (who loses what). Ignore everything else."
)

ADDENDUM_PROMPT = "money_addendum"


def money_addendum() -> tuple[str, str]:
    """(text, version) appended to the single reviewer's system prompt."""
    return load_prompt(ADDENDUM_PROMPT)

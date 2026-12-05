# Reviewer addendum: money and data-loss guard (IDO_MONEYGUARD_ENABLED)

PROMPT_VERSION: money-v1

## Money and data loss (this PR touches payment, money or schema code)

Ido's trusted money guard found payment, money or migration code in this diff.
On top of your normal review, check these and report only real defects you can
point at in the diff, with the money or data consequence (who loses what):

- Payment webhooks (Razorpay, Stripe, PayPal): the signature is verified on the
  raw body before anything is trusted; the event id (or payment id) is stored
  and checked so a redelivered event does not grant goods or credits twice.
- Double charges: a charge, payout or transfer retried without an idempotency
  key; a balance, stock or seat count changed by read-modify-write without a
  row lock (select_for_update / FOR UPDATE) or a single atomic UPDATE; two
  money writes that must both happen but are not in one transaction.
- Money values: binary floats for amounts, rounding on floats, mixing minor
  and major units (paise and rupees, cents and dollars), mixing currencies.
- Refunds: an ownership or admin check before refunding, and the refund capped
  at what was captured minus earlier refunds.
- Endpoints that move money or change admin state have authentication.
- Migrations: dropping or renaming a column or table, narrowing a type,
  deleting rows, or adding NOT NULL without a server default on an existing
  table. Ignore these inside a downgrade/down function.

Do not report a money concern the diff already handles. An empty list is fine.

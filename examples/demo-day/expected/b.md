──────────────────────────────────────────────────────────────────────────────
PR (b) Payments: Razorpay webhook + drop legacy wallet column
──────────────────────────────────────────────────────────────────────────────
┌─ inline comment on alembic/versions/0002_drop_legacy_wallet.py:13
🟠 **High** · `correctness` · **Migration drops a column (data is lost)** · 95% confident

**Evidence** · `alembic/versions/0002_drop_legacy_wallet.py:13`

```python
op.drop_column("users", "legacy_wallet_balance")
```

**Why it matters**

Dropping a column deletes its data for every row, and the code still running during the deploy may read or write it. There is no undo once the migration has run in production.

Fix: Ship it in two steps: stop using the column and deploy, back the data up (or copy it to its new home), then drop it in a later migration. Make sure downgrade() can restore it.

Class: CWE-404.

<details>
<summary>Verifier and details</summary>

*Found by Ido money guard (`ido.money.migration-drop-column`, CWE-404)*

`F-ID001` · static analysis (deterministic) + G0

</details>
└────────────────────────────────────────
┌─ inline comment on shop/payments/razorpay_webhook.py:10
🟠 **High** · `correctness` · **Payment webhook has no idempotency (event id is never stored or checked)** · 85% confident

**Evidence** · `shop/payments/razorpay_webhook.py:10`

```python
@router.post("/payments/razorpay/webhook")
```

**Why it matters**

Providers deliver webhooks at least once and retry on timeouts, so the same "payment succeeded" event can arrive two or more times. This handler grants the order, credits or seats every time it runs and never records or checks the event id, so a retry double-credits the customer.

Fix: Store the provider event id (or payment id) in a table with a UNIQUE constraint and skip the event when the insert conflicts, or check that the order is not already paid inside the same transaction.

Class: CWE-837.

<details>
<summary>Verifier and details</summary>

**Verifier:** Re-derived from the quoted lines; the defect is real.

*Found by Ido money guard (`ido.money.webhook-no-idempotency`, CWE-837)*

`F-ID002` · verified: G0 + G2 CONFIRMED

</details>
└────────────────────────────────────────
┌─ inline comment on shop/payments/razorpay_webhook.py:10
🟠 **High** · `security` · **Payment webhook accepts events without verifying the signature** · 85% confident

**Evidence** · `shop/payments/razorpay_webhook.py:10`

```python
@router.post("/payments/razorpay/webhook")
```

**Why it matters**

This payment webhook handler never checks the provider signature (Stripe-Signature, X-Razorpay-Signature or PayPal's verify call). Anyone who finds the URL can post a fake "payment succeeded" event and get paid orders, credits or seats for free.

Fix: Verify the raw body before trusting it: stripe.Webhook.construct_event / stripe.webhooks.constructEvent, razorpay utility.verify_webhook_signature / validateWebhookSignature, or PayPal verify-webhook-signature. Compare with hmac.compare_digest, never ==.

Class: CWE-345.

<details>
<summary>Verifier and details</summary>

**Verifier:** Re-derived from the quoted lines; the defect is real.

*Found by Ido money guard (`ido.money.webhook-no-signature`, CWE-345)*

`F-ID003` · verified: G0 + G2 CONFIRMED

</details>
└────────────────────────────────────────
┌─ review summary comment
### 🔍 Ido review

| Verdict | Findings | Files |
|:--|:--|:-:|
| 🟠 Fix before merge | 🟠 3 high | 2 |

| | Finding | Where | Confidence |
|:-:|:--|:--|:-:|
| 🟠 | Migration drops a column (data is lost) | [`alembic/versions/0002_drop_legacy_wallet.py:13`](https://github.com/ido-demo/kirana-shop/blob/c6e1423260e7380f02695b14bb491db1cbd2ffe0/alembic/versions/0002_drop_legacy_wallet.py#L13) | 95% confident |
| 🟠 | Payment webhook has no idempotency (event id is never stored or checked) | [`shop/payments/razorpay_webhook.py:10`](https://github.com/ido-demo/kirana-shop/blob/c6e1423260e7380f02695b14bb491db1cbd2ffe0/shop/payments/razorpay_webhook.py#L10) | 85% confident |
| 🟠 | Payment webhook accepts events without verifying the signature | [`shop/payments/razorpay_webhook.py:10`](https://github.com/ido-demo/kirana-shop/blob/c6e1423260e7380f02695b14bb491db1cbd2ffe0/shop/payments/razorpay_webhook.py#L10) | 85% confident |

*Proof tests finished: 0 of 3 proven.*

**Money/data risk: HIGH** · 1 money/data finding(s) on changed lines: Migration drops a column (data is lost) (`alembic/versions/0002_drop_legacy_wallet.py:13`). 2 possible money/data issue(s) from lower-confidence rules went to the verifier. The money review confirmed 2 finding(s).

The webhook trusts every delivery and the migration loses data. (Canned demo answer.)

<details>
<summary>Review details</summary>

- Static analysis: Ido money guard rules-v2. 3 finding(s) on changed lines.
- reviewer prompt v1 · canned-demo (offline, no API calls)

</details>

---
*3 findings · cost $0.000 · model canned-demo (offline, no API calls) · <t>s*
└────────────────────────────────────────
┌─ check run "Ido": failure
Ido: 3 issues, 0 proven

**Proof tests: 0 of 3 proven.** The findings stand as posted, without a failing test.

| Severity | Count |
|:--|:-:|
| 🟠 high | 3 |

The findings are inline comments on the pull request.

*Check policy: fails on high and above (`IDO_CHECK_RUN_FAIL_ON`).*

*3 findings · cost $0.000 · model canned-demo (offline, no API calls) · <t>s*
└────────────────────────────────────────
proof job: done · proven 0 · comments edited 0
timings: review posted <t> s · proof job <t> s · total <t> s

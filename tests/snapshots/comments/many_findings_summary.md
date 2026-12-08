### 🔍 Ido review

| Verdict | Findings | Files |
|:--|:--|:-:|
| 🔴 Fix before merge | 🔴 1 critical · 🟠 1 high · 🟡 1 medium · 🔵 1 low | 4 |

| | Finding | Where | Confidence |
|:-:|:--|:--|:-:|
| 🔴 | Refund endpoint has no auth check | [`app/payments/refunds.py:18-21`](https://github.com/acme/shop/blob/9f1c2ab0d3e4f5a6b7c8d9e0f1a2b3c4d5e6f7a8/app/payments/refunds.py#L18-L21) | 97% confident |
| 🟠 | Webhook handler charges twice on retry | [`app/payments/webhook.py:42`](https://github.com/acme/shop/blob/9f1c2ab0d3e4f5a6b7c8d9e0f1a2b3c4d5e6f7a8/app/payments/webhook.py#L42) | 91% confident |
| 🟡 | Migration drops `amount_paise` without a backfill | [`db/migrations/0042_drop_amount.py:7-9`](https://github.com/acme/shop/blob/9f1c2ab0d3e4f5a6b7c8d9e0f1a2b3c4d5e6f7a8/db/migrations/0042_drop_amount.py#L7-L9) | 78% confident |
| 🔵 | Order lookup runs once per line item | [`app/orders/views.py:87-88`](https://github.com/acme/shop/blob/9f1c2ab0d3e4f5a6b7c8d9e0f1a2b3c4d5e6f7a8/app/orders/views.py#L87-L88) | 62% confident |

Two money-path issues and a risky migration.

<details>
<summary>Review details</summary>

- Skipped (lockfiles/vendored/budget): `package-lock.json`
- 2 candidate finding(s) were produced but rejected or uncertain: not posted, stored for eval.
- Static analysis: Semgrep 1.180.0. 0 finding(s) on changed lines.
- reviewer prompt v3 · anthropic/claude-haiku-5-5

</details>

---
*4 findings · cost $0.012 · model anthropic/claude-haiku-5-5 · 41s*

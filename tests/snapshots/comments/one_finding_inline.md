🟠 **High** · `security` · **Webhook handler charges twice on retry** · 91% confident

**Evidence** · `app/payments/webhook.py:42`

```python
charge = create_charge(order, amount)
```

**Why it matters:** Razorpay retries a webhook until it gets a 2xx. The handler creates the charge before it checks `event_id`, so a retry after a timeout charges the customer again.

**💡 Suggested fix**

Make the charge idempotent on the webhook event id:

```suggestion
    charge = create_charge(order, amount, idempotency_key=event_id)
```

<details>
<summary>Verifier and details</summary>

**Verifier:** create_charge runs before the check.

`F-7Q2K1` · verified: G0 + G2 CONFIRMED

</details>

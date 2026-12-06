🟠 **High** · `security` · **Webhook handler charges twice on retry**

**Why it matters:** Razorpay retries a webhook until it gets a 2xx. The handler creates the charge before it checks `event_id`, so a retry after a timeout charges the customer again.

**💡 Suggested fix**

Return early when the event was already handled:

```suggestion
    if Event.seen(event_id):
        return ok()
```

<details>
<summary>Evidence and details</summary>

**Evidence**

```python
charge = create_charge(order, amount)
```

**Verifier:** create_charge runs before the check.

`F-7Q2K1` · `app/payments/webhook.py:42` · confidence 0.91 · verified: G0 + G2 CONFIRMED

</details>

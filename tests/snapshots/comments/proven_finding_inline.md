🟠 **High** · `security` · **Webhook handler charges twice on retry** · 91% confident

**Evidence** · `app/payments/webhook.py:42`

```python
charge = create_charge(order, amount)
```

✅ **Proven:** test fails on this PR

**Why it matters:** Razorpay retries a webhook until it gets a 2xx. The handler creates the charge before it checks `event_id`, so a retry after a timeout charges the customer again.

**💡 Suggested fix**

Make the charge idempotent on the webhook event id:

```suggestion
    charge = create_charge(order, amount, idempotency_key=event_id)
```

<details>
<summary>Test, verifier and details</summary>

**Verifier:** create_charge runs before the check.

**Test**

```python
def test_retry_charges_once(client):
    client.post('/webhook', json=EVENT)
    client.post('/webhook', json=EVENT)
    assert Charge.objects.count() == 1
```

**Run it**

```bash
pytest tests/ido_proof/test_webhook_retry.py -q
```

**Output**

```
E   assert 2 == 1
```

`F-7Q2K1` · verified: G0 + G2 CONFIRMED

</details>

🔴 **Critical** · `security` · **Refund endpoint has no auth check**

**Why it matters:** Any logged-in user can POST a refund for any order id: money leaves the account with no admin check.

**💡 Suggested fix**

Add `@require_role('admin')` to `refund()`.

<details>
<summary>Evidence and details</summary>

**Evidence**

```python
@router.post('/refunds/{order_id}')
def refund(order_id: int):
```

**Verifier:** create_charge runs before the check.

`F-CRIT1` · `app/payments/refunds.py:18-21` · confidence 0.91 · verified: G0 + G2 CONFIRMED

</details>

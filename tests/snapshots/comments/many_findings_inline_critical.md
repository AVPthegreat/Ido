🔴 **Critical** · `security` · **Refund endpoint has no auth check** · 97% confident

**Evidence** · `app/payments/refunds.py:18-21`

```python
@router.post('/refunds/{order_id}')
def refund(order_id: int):
```

**Why it matters:** Any logged-in user can POST a refund for any order id: money leaves the account with no admin check.

**💡 Suggested fix**

Add `@require_role('admin')` to `refund()`.

<details>
<summary>Verifier and details</summary>

**Verifier:** No role check on the route or inside refund().

`F-CRIT1` · verified: G0 + G2 CONFIRMED

</details>

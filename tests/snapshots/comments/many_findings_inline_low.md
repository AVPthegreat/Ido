🔵 **Low** · `performance` · **Order lookup runs once per line item** · 62% confident

**Evidence** · `app/orders/views.py:87-88`

```python
for item in cart.items:
    order = Order.get(item.order_id)
```

**Why it matters:** `Order.get` runs inside the loop: one query per item.

<details>
<summary>Verifier and details</summary>

`F-LOW01` · verified by G0

</details>

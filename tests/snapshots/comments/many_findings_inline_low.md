🔵 **Low** · `performance` · **Order lookup runs once per line item**

**Why it matters:** `Order.get` runs inside the loop: one query per item.

<details>
<summary>Evidence and details</summary>

**Evidence**

```python
for item in cart.items:
    order = Order.get(item.order_id)
```

`F-LOW01` · `app/orders/views.py:88` · confidence 0.91 · verified by G0

</details>

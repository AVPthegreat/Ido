🟡 **Medium** · `correctness` · **Migration drops `amount_paise` without a backfill**

**Why it matters:** The column is dropped in the same release that stops writing it; a rollback finds the data gone.

**💡 Suggested fix**

Copy the column into `amount_minor` first, drop it in a later release.

<details>
<summary>Evidence and details</summary>

**Evidence**

```python
op.drop_column('orders', 'amount_paise')
```

**Verifier:** create_charge runs before the check.

`F-MED01` · `db/migrations/0042_drop_amount.py:7-9` · confidence 0.91 · verified: G0 + G2 CONFIRMED

</details>

──────────────────────────────────────────────────────────────────────────────
PR (a) Cart: table-driven bulk discount tiers
──────────────────────────────────────────────────────────────────────────────
┌─ inline comment on shop/cart.py:14
🟠 **High** · ✅ PROVEN · `correctness` · **Bulk discount starts one unit late: 10 units get no discount** · 93% confident

**Evidence** · `shop/cart.py:14`

```python
        if qty > min_units:
```

**Why it matters:** The docstring and the old code give 10% off from 10 units and 20% from 50. `qty > min_units` skips the boundary: 10 units get 0% and 50 units get 10%, so every customer who orders exactly a tier's minimum is overcharged.

**💡 Suggested fix**

if qty >= min_units:

<details>
<summary>Verifier and details</summary>

**Verifier:** Re-derived from the quoted lines; the defect is real.

`F-ID001` · verified: G0 + G2 CONFIRMED

</details>

<!-- ido-proof -->
**Proof**: this test fails on the PR head (`72e12d1`) with AssertionError and passes on the base (`4420f33`).
```python
from shop.cart import bulk_discount_percent


def test_ten_units_get_the_ten_percent_tier():
    assert bulk_discount_percent(10) == 10
```
**Review the test before running it.** Save it as `test_ido_proof_f_id001.py` at the repository root, then run it in a throwaway container (no network, the repository mounted read-only):
```sh
docker run --rm --network none --cap-drop ALL --security-opt no-new-privileges -v "$PWD":/src:ro -w /src -e PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 ido-proof-python:3.12 python -I -B -c 'import sys, pytest; sys.path += ["/src", "/src/src"]; sys.exit(pytest.main(["-q", "-p", "no:cacheprovider", "--noconftest", "-c", "/dev/null", "-o", "addopts=", "--import-mode=append", "--rootdir=/src", "--confcutdir=/src", "test_ido_proof_f_id001.py"]))'
```
The image needs Python with pytest; build it once (this step uses the network):
```sh
printf 'FROM python:3.12-slim\nRUN pip install --no-cache-dir pytest\n' | docker build -t ido-proof-python:3.12 -
```
It passes once the bug is fixed.
└────────────────────────────────────────
┌─ review summary comment
### 🔍 Ido review

| Verdict | Findings | Files |
|:--|:--|:-:|
| 🟠 Fix before merge | 🟠 1 high | 1 |

| | Finding | Where | Confidence |
|:-:|:--|:--|:-:|
| 🟠 | Bulk discount starts one unit late: 10 units get no discount | [`shop/cart.py:14`](https://github.com/ido-demo/kirana-shop/blob/72e12d1f88bdac86069fecac726b0ed82a8fe30d/shop/cart.py#L14) | 93% confident |

*Proof tests finished: 1 of 1 proven.*

**Money/data risk: NONE** · no payment, money or migration code changed.

One real boundary bug in the new bulk-discount tiers. (Canned demo answer.)

<details>
<summary>Review details</summary>

- Static analysis: Ido money guard rules-v2. 0 finding(s) on changed lines.
- reviewer prompt v1 · canned-demo (offline, no API calls)

</details>

---
*1 finding · cost $0.000 · model canned-demo (offline, no API calls) · <t>s*
└────────────────────────────────────────
┌─ check run "Ido": failure
Ido: 1 issue, 1 proven

**Proof tests: 1 of 1 proven.** Each proven finding's inline comment carries the failing test and the command to run it.

| Severity | Count |
|:--|:-:|
| 🟠 high | 1 |

The findings are inline comments on the pull request.

*Check policy: fails on high and above (`IDO_CHECK_RUN_FAIL_ON`).*

*1 finding · cost $0.000 · model canned-demo (offline, no API calls) · <t>s*
└────────────────────────────────────────
proof job: done · proven 1 · comments edited 1
timings: review posted <t> s · proof job <t> s · total <t> s

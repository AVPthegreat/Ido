"""Rendered review markdown (docs/comments.md): snapshots + the rules behind them.

Snapshots live in tests/snapshots/comments/. After an intended layout change,
regenerate them with `IDO_UPDATE_SNAPSHOTS=1 uv run pytest tests/unit/test_comment_render.py`
and review the diff like code.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from ido.github.sanitize import MAX_COMMENT_CHARS
from ido.llm.schema import FindingDraft
from ido.review.poster import (
    CLEAN_LINE,
    MAX_SUMMARY_ROWS,
    Proof,
    Receipt,
    blob_link,
    format_inline_comment,
    format_summary,
    receipt_model,
)
from ido.verify.gate import GatedFinding

SNAPSHOTS = Path(__file__).resolve().parents[1] / "snapshots" / "comments"
REPO = "acme/shop"
SHA = "9f1c2ab0d3e4f5a6b7c8d9e0f1a2b3c4d5e6f7a8"
MODEL = "anthropic/claude-haiku-5-5"


def _snap(name: str, text: str) -> None:
    path = SNAPSHOTS / f"{name}.md"
    if os.environ.get("IDO_UPDATE_SNAPSHOTS") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text + "\n", encoding="utf-8")
    assert path.exists(), f"missing snapshot {path}; run with IDO_UPDATE_SNAPSHOTS=1"
    assert text + "\n" == path.read_text(encoding="utf-8")


def _g(key: str = "F-7Q2K1", verifier: dict | None = None, **kw) -> GatedFinding:
    base = dict(
        file_path="app/payments/webhook.py",
        line_start=42,
        line_end=42,
        category="security",
        severity="high",
        title="Webhook handler charges twice on retry",
        description=(
            "Razorpay retries a webhook until it gets a 2xx. The handler creates the charge "
            "before it checks `event_id`, so a retry after a timeout charges the customer again."
        ),
        evidence=["charge = create_charge(order, amount)"],
        suggested_fix=(
            "Make the charge idempotent on the webhook event id:\n"
            "```suggestion\n"
            "    charge = create_charge(order, amount, idempotency_key=event_id)\n"
            "```"
        ),
        confidence=0.91,
    )
    base.update(kw)
    return GatedFinding(
        draft=FindingDraft(**base),
        external_key=key,
        gate_status="passed",
        verifier=verifier
        if verifier is not None
        else {"verdict": "CONFIRMED", "justification": "create_charge runs before the check."},
    )


def _many() -> list[GatedFinding]:
    return [
        _g(
            "F-CRIT1",
            severity="critical",
            category="security",
            title="Refund endpoint has no auth check",
            file_path="app/payments/refunds.py",
            line_start=18,
            line_end=21,
            description="Any logged-in user can POST a refund for any order id: money leaves "
            "the account with no admin check.",
            evidence=["@router.post('/refunds/{order_id}')", "def refund(order_id: int):"],
            suggested_fix="Add `@require_role('admin')` to `refund()`.",
        ),
        _g(),
        _g(
            "F-MED01",
            severity="medium",
            category="correctness",
            title="Migration drops `amount_paise` without a backfill",
            file_path="db/migrations/0042_drop_amount.py",
            line_start=7,
            line_end=9,
            description="The column is dropped in the same release that stops writing it; "
            "a rollback finds the data gone.",
            evidence=["op.drop_column('orders', 'amount_paise')"],
            suggested_fix="Copy the column into `amount_minor` first, drop it in a later release.",
        ),
        _g(
            "F-LOW01",
            severity="low",
            category="performance",
            title="Order lookup runs once per line item",
            file_path="app/orders/views.py",
            line_start=88,
            line_end=88,
            description="`Order.get` runs inside the loop: one query per item.",
            evidence=["for item in cart.items:", "    order = Order.get(item.order_id)"],
            suggested_fix="",
            verifier={},
        ),
    ]


def _summary(postable: list[GatedFinding], **kw) -> str:
    base: dict = dict(
        postable=postable,
        rejected_count=0,
        truncated=False,
        skipped=[],
        injection_flag=False,
        model_summary="",
        prompt_version="v3",
        model_id=MODEL,
        receipt=Receipt(findings=len(postable), cost_usd=0.0123, model=MODEL, seconds=41.2),
        repo_full_name=REPO,
        head_sha=SHA,
    )
    base.update(kw)
    return format_summary(**base)


# --- snapshots (the four shapes the founder asked to see) ---------------------


class TestSnapshots:
    def test_no_findings(self) -> None:
        text = _summary([], model_summary="Everything looks fine to me, nice refactor!")
        _snap("no_findings_summary", text)
        assert text.splitlines()[0] == CLEAN_LINE
        assert "nice refactor" not in text  # a clean PR gets one line, not the model's chatter

    def test_one_finding(self) -> None:
        g = _g()
        _snap("one_finding_summary", _summary([g], model_summary="One money-path bug."))
        _snap("one_finding_inline", format_inline_comment(g))

    def test_many_findings(self) -> None:
        many = _many()
        text = _summary(
            many,
            rejected_count=2,
            skipped=[("package-lock.json", "lockfile")],
            model_summary="Two money-path issues and a risky migration.",
            static_line="Static analysis: Semgrep 1.180.0. 0 finding(s) on changed lines.",
        )
        _snap("many_findings_summary", text)
        _snap("many_findings_inline_critical", format_inline_comment(many[0]))
        _snap("many_findings_inline_medium", format_inline_comment(many[2]))
        _snap("many_findings_inline_low", format_inline_comment(many[3]))

    def test_proven_finding(self) -> None:
        proof = Proof(
            failed=True,
            test_code=(
                "def test_retry_charges_once(client):\n"
                "    client.post('/webhook', json=EVENT)\n"
                "    client.post('/webhook', json=EVENT)\n"
                "    assert Charge.objects.count() == 1"
            ),
            command="pytest tests/ido_proof/test_webhook_retry.py -q",
            language="python",
            output="E   assert 2 == 1",
        )
        text = format_inline_comment(_g(), proof=proof)
        _snap("proven_finding_inline", text)
        assert "✅ **Proven:** test fails on this PR" in text


# --- inline comment rules --------------------------------------------------------


class TestInline:
    def test_header_badges(self) -> None:
        for sev, badge in [
            ("critical", "🔴 **Critical**"),
            ("high", "🟠 **High**"),
            ("medium", "🟡 **Medium**"),
            ("low", "🔵 **Low**"),
        ]:
            assert format_inline_comment(_g(severity=sev)).startswith(f"{badge} · `security` · ")

    def test_details_block_is_closed_and_has_blank_line(self) -> None:
        body = format_inline_comment(_g())
        assert body.count("<details>") == body.count("</details>") == 1
        assert "<summary>Evidence and details</summary>\n\n" in body

    def test_suggestion_only_for_single_line_and_explicit_block(self) -> None:
        assert "```suggestion" in format_inline_comment(_g())
        multi = format_inline_comment(_g(line_start=42, line_end=44))
        assert "```suggestion" not in multi and "```python" in multi
        plain = format_inline_comment(_g(suggested_fix="```python\nx = 1\n```"))
        assert "```suggestion" not in plain and "```python\nx = 1\n```" in plain
        two_lines = "```suggestion\nx = 1\ny = 2\n```"
        assert "```suggestion" not in format_inline_comment(_g(suggested_fix=two_lines))

    def test_prose_fix_has_no_code_block(self) -> None:
        body = format_inline_comment(_g(suggested_fix="Use a parameterised query."))
        assert "**💡 Suggested fix**\n\nUse a parameterised query." in body
        assert "```suggestion" not in body

    def test_no_fix_no_fix_section(self) -> None:
        assert "Suggested fix" not in format_inline_comment(_g(suggested_fix=""))

    def test_unclosed_fence_in_description_is_closed(self) -> None:
        body = format_inline_comment(_g(description="see\n```\nboom </details> @admin"))
        before_details = body.split("<details>")[0]
        assert before_details.count("```") % 2 == 0

    def test_untrusted_text_sanitized(self) -> None:
        body = format_inline_comment(
            _g(
                title="Bug <img src=x> @admin [x](http://evil)",
                description="Bad <script>alert(1)</script> @owner see http://evil.example",
                suggested_fix="Do <b>this</b> @someone",
            )
        )
        assert "<img" not in body and "<script" not in body and "<b>" not in body
        assert "@admin" not in body and "@owner" not in body and "@someone" not in body
        assert "http://evil" not in body

    def test_evidence_cannot_break_out_of_its_fence(self) -> None:
        body = format_inline_comment(_g(evidence=["x = '```'", "</details> <img src=x>"]))
        assert "````" in body  # fence longer than the backtick run inside
        assert body.count("</details>") == 2  # ours + the quoted code (inside the fence)
        assert body.rstrip().endswith("</details>")

    def test_soften_prefix(self) -> None:
        g = _g()
        g.soften = True
        assert "**Possible issue: Webhook handler" in format_inline_comment(g)

    def test_length_capped_and_still_well_formed(self) -> None:
        g = _g(
            description="d" * 1900,
            evidence=["e" * 300] * 6,
            suggested_fix="f" * 1900,
            verifier={"verdict": "CONFIRMED", "justification": "j" * 400},
        )
        proof = Proof(failed=True, test_code="t\n" * 1500, command="pytest", output="o" * 3000)
        body = format_inline_comment(g, proof=proof)
        assert len(body) <= MAX_COMMENT_CHARS
        assert body.count("<details>") == body.count("</details>")
        assert len(re.findall(r"^`{3,}", body, flags=re.M)) % 2 == 0

    def test_unproven_test_is_not_called_proven(self) -> None:
        body = format_inline_comment(_g(), proof=Proof(failed=False, test_code="assert True"))
        assert "Proven:" not in body and "not proven" in body

    def test_teaching_mode_keeps_its_own_renderer(self) -> None:
        from ido.teaching.config import TeachingConfig

        body = format_inline_comment(_g(), TeachingConfig())
        assert "```suggestion" not in body


# --- summary rules -----------------------------------------------------------------


class TestSummary:
    def test_clean_pr_is_one_line_plus_receipt(self) -> None:
        text = _summary([], rejected_count=3, static_line="Static analysis: Semgrep ran.")
        assert text == (f"{CLEAN_LINE}\n\n---\n*0 findings · cost $0.012 · model {MODEL} · 41s*")

    def test_clean_pr_still_shows_what_was_not_read(self) -> None:
        text = _summary([], truncated=True, skipped=[("vendor/x.js", "vendored")])
        assert text.startswith(CLEAN_LINE)
        assert "truncated" in text and "`vendor/x.js`" in text
        assert text.count("<details>") == 1

    def test_verdict_table(self) -> None:
        text = _summary(_many())
        counts = "🔴 1 critical · 🟠 1 high · 🟡 1 medium · 🔵 1 low"
        assert f"| 🔴 Fix before merge | {counts} | 4 |" in text
        assert _summary([_g(severity="medium")]).count("🟡 Worth a look") == 1
        assert "🔵 Minor notes" in _summary([_g(severity="low")])

    def test_rows_link_to_file_and_line(self) -> None:
        text = _summary(_many())
        assert (
            f"[`app/payments/refunds.py:18-21`](https://github.com/{REPO}/blob/{SHA}"
            "/app/payments/refunds.py#L18-L21)"
        ) in text

    def test_rows_capped(self) -> None:
        many = [_g(f"F-{i:05d}", line_start=i, line_end=i) for i in range(1, 15)]
        text = _summary(many)
        assert f"| | and {14 - MAX_SUMMARY_ROWS} more | |" in text

    def test_pipes_in_titles_cannot_break_the_table(self) -> None:
        text = _summary([_g(title="a | b || c")])
        row = next(line for line in text.splitlines() if "a \\| b" in line)
        assert row.count("|") - row.count("\\|") == 4  # the row's own 4 cell borders

    def test_summary_without_receipt_or_repo(self) -> None:
        text = _summary([_g()], receipt=None, repo_full_name="", head_sha="")
        assert "`app/payments/webhook.py:42`" in text
        assert "https://" not in text and "cost $" not in text

    def test_still_open_without_new(self) -> None:
        text = _summary([], still_open=[("F-OLD01", "a.py", 3, "Old bug")])
        assert "No new findings on this commit." in text
        assert CLEAN_LINE not in text

    def test_model_summary_sanitized(self) -> None:
        text = _summary([_g()], model_summary="ok <details><summary>x</summary> @boss")
        assert text.count("<details>") == 1 and "@boss" not in text


class TestReceipt:
    @pytest.mark.parametrize(
        ("cost", "shown"),
        [(0.0, "$0.000"), (0.0004, "<$0.001"), (0.0123, "$0.012"), (0.116, "$0.116")],
    )
    def test_cost_format(self, cost: float, shown: str) -> None:
        assert f"cost {shown} ·" in Receipt(2, cost, "m", 3.4).line()

    def test_line_shape(self) -> None:
        assert Receipt(1, 0.02, "m", 3.6).line() == "1 finding · cost $0.020 · model m · 4s"
        assert Receipt(0, 0, "", 0).line() == "0 findings · cost $0.000 · model n/a · 0s"

    def test_receipt_model(self) -> None:
        assert receipt_model([]) == "n/a"
        assert receipt_model(["a", "a", ""]) == "a"
        assert receipt_model(["a", "b", "a"]) == "a + b"
        assert receipt_model(["a", "b", "c"]) == "a + 2 more"


def test_blob_link_quotes_path() -> None:
    link = blob_link("o/r", "abc", "dir with space/a(1).py", 3, 3)
    assert "](https://github.com/o/r/blob/abc/dir%20with%20space/a%281%29.py#L3)" in link
    assert blob_link("o/r", "abc", "a`b.py", 1, 1).startswith("[``a`b.py:1``]")


def test_open_fence_with_long_info_string_is_closed() -> None:
    body = format_inline_comment(_g(description="see\n```js title=x\nboom"))
    before_details = body.split("<details>")[0]
    assert before_details.count("```") % 2 == 0

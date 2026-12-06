"""Money and data-loss guard end to end (APPROVAL.md P0-3 demo).

The demo PR adds a Razorpay webhook without a signature or idempotency check
and an Alembic migration that drops a column. With IDO_MONEYGUARD_ENABLED the
drop column (a HIGH-confidence rule) posts as a trusted static finding; the
two webhook findings (MEDIUM-confidence rules) are candidates: the multi
pipeline (the default) posts them once the G2 verifier confirms them, the
single pipeline (no verifier) keeps them unposted as hints. The summary says
"Money/data risk: HIGH". With the flag off (default) nothing changes.
Fake LLM and fake GitHub only: no network, no cost.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from ido.db.models import AuditEvent, Finding, Installation, PullRequest, Repository, Review
from ido.db.models import ReviewJob as Job
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM

WEBHOOK_PATH = "app/payments/razorpay_webhook.py"
MIGRATION_PATH = "alembic/versions/7c1d_drop_legacy_balance.py"

WEBHOOK = """import json

from fastapi import APIRouter, Request

from app.models import Order

router = APIRouter()


@router.post("/payments/razorpay/webhook")
async def razorpay_webhook(request: Request) -> dict:
    payload = json.loads(await request.body())
    if payload["event"] == "payment.captured":
        entity = payload["payload"]["payment"]["entity"]
        await Order.mark_paid(entity["order_id"])
    return {"status": "ok"}
"""

MIGRATION = """from alembic import op


def upgrade() -> None:
    op.drop_column("users", "legacy_wallet_balance")


def downgrade() -> None:
    pass
"""


def _patch(path: str, text: str) -> str:
    lines = text.splitlines()
    body = "\n".join("+" + ln for ln in lines)
    return f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,{len(lines)} @@\n{body}\n"


MONEY_FILES = [
    {"filename": WEBHOOK_PATH, "status": "added", "patch": _patch(WEBHOOK_PATH, WEBHOOK)},
    {"filename": MIGRATION_PATH, "status": "added", "patch": _patch(MIGRATION_PATH, MIGRATION)},
]
CONTENTS = {WEBHOOK_PATH: WEBHOOK, MIGRATION_PATH: MIGRATION}
HEAD = "b" * 40
PULL = {
    "number": 9,
    "title": "Razorpay webhook + drop legacy balance",
    "body": "",
    "state": "open",
    "head": {"sha": HEAD, "ref": "feature/rzp"},
    "base": {"sha": "0" * 40, "ref": "main"},
}
EMPTY = {"findings": [], "injection_flag": False, "summary": "Looks fine."}


def _seed(session):
    inst = Installation(installation_id=1, account_login="org", account_type="Organization")
    session.add(inst)
    session.flush()
    repo = Repository(github_repo_id=10, installation_id=inst.id, full_name="org/shop")
    session.add(repo)
    session.flush()
    pr = PullRequest(repository_id=repo.id, number=9, head_sha=HEAD)
    session.add(pr)
    session.flush()
    job = Job(pull_request_id=pr.id, trigger="webhook", commit_sha=HEAD)
    session.add(job)
    session.commit()
    return job, pr, repo


def _run(db_session, monkeypatch, llm: FakeLLM, *, enabled: bool, pipeline: str = "single"):
    monkeypatch.setenv("IDO_PIPELINE", pipeline)
    monkeypatch.setenv("IDO_MONEYGUARD_ENABLED", "true" if enabled else "false")
    from ido.core.config import get_settings

    get_settings.cache_clear()
    from ido.review.pipeline import run_pipeline

    job, pr, repo = _seed(db_session)
    gh = FakeGitHubClient(pull=PULL, files=MONEY_FILES, file_contents=CONTENTS)
    result = run_pipeline(
        db_session,
        job=job,
        pull_request=pr,
        repository=repo,
        llm=llm,
        github=gh,
        repo_config=None,
    )
    post = next(c for c in gh.calls if c["op"] == "post_review")
    return result, post


class TestSinglePipeline:
    def test_flag_on_flags_exact_lines_and_high_risk(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        llm = FakeLLM([EMPTY])
        result, post = _run(db_session, monkeypatch, llm, enabled=True)

        anchors = sorted((c["path"], c["line"]) for c in post["comments"])
        # only the trusted drop column posts: the webhook candidates need the
        # verifier, which the single pipeline does not have
        assert anchors == [(MIGRATION_PATH, 5)]
        bodies = "\n".join(c["body"] for c in post["comments"])
        assert "Migration drops a column" in bodies
        assert "Ido money guard" in bodies  # provenance label

        assert "**Money/data risk: HIGH**" in post["body"]
        assert "**Money/data risk: HIGH**" in result.summary
        assert "2 possible money/data issue(s) from lower-confidence rules" in post["body"]

        rows = list(db_session.scalars(select(Finding)))
        rules = sorted(
            m["rule_id"]
            for f in rows
            for m in (f.evidence or {}).get("provenance", {}).get("static", [])
        )
        assert rules == [
            "ido.money.migration-drop-column",
            "ido.money.webhook-no-idempotency",
            "ido.money.webhook-no-signature",
        ]
        # the candidates are stored (for eval), rejected, with the reason
        webhook_rows = [f for f in rows if f.file_path == WEBHOOK_PATH]
        assert len(webhook_rows) == 2
        assert all(f.gate_status == "rejected" for f in webhook_rows)
        assert all("needs the verifier" in str(f.gate_reason) for f in webhook_rows)
        review = db_session.scalar(select(Review))
        assert review.models["money_risk"]["level"] == "high"
        assert review.models["static"]["moneyguard"]["status"] == "ok"

        actions = [a.action for a in db_session.scalars(select(AuditEvent))]
        assert "money_guard_completed" in actions
        # focused model pass: the reviewer got the money checklist
        assert "Money and data loss" in llm.calls[0]["system"]
        # the reviewer also sees the guard's results as static-analysis context
        assert "ido.money.migration-drop-column" in llm.calls[0]["user"]

    def test_flag_off_changes_nothing(self, db_session, monkeypatch: pytest.MonkeyPatch) -> None:
        llm = FakeLLM([EMPTY])
        result, post = _run(db_session, monkeypatch, llm, enabled=False)
        assert post["comments"] == []
        assert "Money/data" not in post["body"]
        assert "Money and data loss" not in llm.calls[0]["system"]
        review = db_session.scalar(select(Review))
        assert "money_risk" not in (review.models or {})
        actions = [a.action for a in db_session.scalars(select(AuditEvent))]
        assert "money_guard_completed" not in actions

    def test_guard_crash_does_not_fail_the_review(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def boom(*_a, **_k):
            raise RuntimeError("rules broke")

        monkeypatch.setattr("ido.moneyguard.guard.run_moneyguard", boom)
        llm = FakeLLM([EMPTY])
        result, post = _run(db_session, monkeypatch, llm, enabled=True)
        assert result.posted
        assert "Money/data" not in post["body"]
        actions = [a.action for a in db_session.scalars(select(AuditEvent))]
        assert "money_guard_failed" in actions


MONEY_LLM_FINDING = {
    "file_path": WEBHOOK_PATH,
    "line_start": 15,
    "line_end": 15,
    "category": "correctness",
    "severity": "high",
    "title": "Order marked paid without checking the captured amount",
    "description": (
        "mark_paid trusts the webhook's order id but never compares the captured "
        "amount with the order total, so a partial payment unlocks the full order."
    ),
    "evidence": ['await Order.mark_paid(entity["order_id"])'],
    "suggested_fix": "Compare entity['amount'] with the order total in paise first.",
    "confidence": 0.9,
}


def _multi_llm(seen_roles: list[str], verdict: str = "CONFIRMED") -> FakeLLM:
    def selector(call: dict) -> dict:
        system = call["system"]
        if "TriageAgent" in system:
            return {
                "pr_type": "code",
                "risk_areas": ["payments"],
                "run_specialists": ["correctness"],
                "injection_flag": False,
            }
        if "SpecialistAgent" in system:
            m = re.search(r"Ido's (\w+) specialist", system)
            role = m.group(1) if m else "?"
            seen_roles.append(role)
            if role == "money":
                return {"findings": [MONEY_LLM_FINDING], "injection_flag": False, "summary": "1"}
            return EMPTY
        if "VerifierAgent" in system:
            n = len(re.findall(r"### \d+\. F-", call["user"]))
            return {
                "verdicts": [
                    {"index": i, "verdict": verdict, "justification": "Checked the handler."}
                    for i in range(1, n + 1)
                ]
            }
        if "JudgeAgent" in system:
            keys = re.findall(r"- (F-[A-Z0-9]{5})", call["user"])
            return {
                "summary": "Webhook trusts unverified events.",
                "decisions": [
                    {"external_key": k, "post": True, "severity": "high", "soften": False}
                    for k in keys
                ],
            }
        raise AssertionError(system[:80])

    return FakeLLM(selector=selector)


class TestMultiPipeline:
    def test_money_specialist_runs_and_counts(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[str] = []
        result, post = _run(
            db_session, monkeypatch, _multi_llm(seen), enabled=True, pipeline="multi"
        )
        assert "money" in seen and "correctness" in seen
        assert any(c["line"] == 15 and c["path"] == WEBHOOK_PATH for c in post["comments"])
        # the guard's webhook candidates, confirmed by the verifier, post too
        assert sum(c["line"] == 10 and c["path"] == WEBHOOK_PATH for c in post["comments"]) == 2
        assert "**Money/data risk: HIGH**" in post["body"]
        assert (
            "2 possible money/data issue(s) from lower-confidence rules went to the verifier"
            in post["body"]
        )
        assert "The money review confirmed 3 finding(s)." in post["body"]

    def test_rejected_candidates_are_not_posted(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Review of PR #41: a lower-confidence money finding is not trusted;
        when the verifier rejects it, it is stored and never posted."""
        seen: list[str] = []
        _, post = _run(
            db_session,
            monkeypatch,
            _multi_llm(seen, verdict="REJECTED"),
            enabled=True,
            pipeline="multi",
        )
        anchors = sorted((c["path"], c["line"]) for c in post["comments"])
        assert anchors == [(MIGRATION_PATH, 5)]  # the trusted drop column only
        assert "**Money/data risk: HIGH**" in post["body"]
        assert "went to the verifier. None confirmed." in post["body"]
        rows = list(db_session.scalars(select(Finding)))
        guard_rows = [
            f
            for f in rows
            if f.file_path == WEBHOOK_PATH
            and (f.evidence or {}).get("provenance", {}).get("static")
        ]
        assert len(guard_rows) == 2 and all(f.gate_status == "rejected" for f in guard_rows)

    def test_money_specialist_not_run_when_flag_off(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: list[str] = []
        _, post = _run(db_session, monkeypatch, _multi_llm(seen), enabled=False, pipeline="multi")
        assert "money" not in seen
        assert "Money/data" not in post["body"]

"""Webhook ingestion: upserts, job creation, action filtering, delivery dedupe."""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from ido.db.models import Delivery, PullRequest, Repository, ReviewJob
from ido.review.ingest import ingest_webhook, record_delivery


@pytest.fixture
def no_enqueue(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    enqueued: list[str] = []
    monkeypatch.setattr(
        "ido.review.ingest.enqueue_review_job", lambda job_id: enqueued.append(job_id)
    )
    return enqueued


class TestRecordDelivery:
    def test_first_recording_true_second_false(self, db_session, golden_webhook) -> None:
        assert (
            record_delivery(
                db_session,
                delivery_guid="g1",
                event="pull_request",
                action="opened",
                payload_sha256="x",
            )
            is True
        )
        db_session.commit()
        assert (
            record_delivery(
                db_session,
                delivery_guid="g1",
                event="pull_request",
                action="opened",
                payload_sha256="x",
            )
            is False
        )

    def test_unique_constraint_is_the_backstop(self, db_session) -> None:
        # Simulate the race the SELECT fast path can miss: a second session
        # inserting the same GUID concurrently must be stopped by the index.
        record_delivery(db_session, delivery_guid="g1", event="e", action=None, payload_sha256="x")
        db_session.commit()

        from sqlalchemy.orm import sessionmaker

        from ido.db.session import get_engine

        other = sessionmaker(bind=get_engine(), expire_on_commit=False)()
        try:
            other.add(Delivery(delivery_guid="g1", event="e", action=None, payload_sha256="x"))
            with pytest.raises(IntegrityError):
                other.commit()
        finally:
            other.close()


class TestIngestWebhook:
    def test_opened_creates_full_chain(self, db_session, golden_webhook, no_enqueue) -> None:
        job = ingest_webhook(db_session, payload=golden_webhook, delivery_guid="g1")
        assert job is not None
        repo = db_session.scalar(select(Repository))
        assert repo.full_name == "ido-test-org/ido-test-repo"
        pr = db_session.scalar(select(PullRequest))
        assert pr.number == 7
        assert pr.head_sha == "abc123def4567890abc123def4567890abc12345"
        assert job.trigger == "webhook"
        assert no_enqueue == [str(job.id)]

    def test_upsert_is_idempotent_for_rows(self, db_session, golden_webhook, no_enqueue) -> None:
        ingest_webhook(db_session, payload=golden_webhook, delivery_guid="g1")
        ingest_webhook(db_session, payload=golden_webhook, delivery_guid="g2")
        assert len(list(db_session.scalars(select(Repository)))) == 1
        assert len(list(db_session.scalars(select(PullRequest)))) == 1
        assert len(list(db_session.scalars(select(ReviewJob)))) == 2  # one job per delivery

    def test_unprocessed_action_returns_none(self, db_session, golden_webhook) -> None:
        payload = {**golden_webhook, "action": "closed"}
        assert ingest_webhook(db_session, payload=payload, delivery_guid="g1") is None

    def test_draft_pr_skipped_until_ready(self, db_session, golden_webhook) -> None:
        payload = {**golden_webhook}
        payload["pull_request"] = {**payload["pull_request"], "draft": True}
        assert ingest_webhook(db_session, payload=payload, delivery_guid="g1") is None

    def test_ready_for_review_processes_draft(self, db_session, golden_webhook, no_enqueue) -> None:
        payload = {**golden_webhook}
        payload["pull_request"] = {**payload["pull_request"], "draft": True}
        payload["action"] = "ready_for_review"
        job = ingest_webhook(db_session, payload=payload, delivery_guid="g1")
        assert job is not None

    def test_enqueue_failure_rolls_back_job(self, db_session, golden_webhook, monkeypatch) -> None:
        def boom(job_id: str) -> str:
            raise RuntimeError("redis down")

        monkeypatch.setattr("ido.review.ingest.enqueue_review_job", boom)
        with pytest.raises(RuntimeError):
            ingest_webhook(db_session, payload=golden_webhook, delivery_guid="g1")
        db_session.rollback()
        assert db_session.scalar(select(ReviewJob)) is None
        assert db_session.scalar(select(Delivery)) is None  # delivery recorded by router, not here

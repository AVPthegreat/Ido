"""Human resolution workflow (BR-007 / TR-008 / US-006) and append-only audit (TR-009).

Covers the spec's TEST-007 (reviewer dismisses a finding: reason stored,
audited) at the service level, the transition rules, learnings feedback,
and the immutability guard for audit_events / resolutions.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from ido.db.models import AuditEvent, Finding, Learning, PullRequest
from ido.db.models_human import AppendOnlyViolation, FindingState, Resolution
from ido.demo.seed import seed_demo
from ido.llm.schema import FindingDraft
from ido.resolution.service import ResolutionError, apply_resolution, current_status
from ido.verify.gate import GatedFinding
from ido.verify.learnings import find_suppression


@pytest.fixture
def seeded(db_session):
    seed_demo(db_session)
    db_session.commit()
    return db_session


def _finding(session, key: str) -> Finding:
    return session.scalar(select(Finding).where(Finding.external_key == key))


class TestApplyResolution:
    def test_dismiss_stores_reason_and_audits(self, seeded) -> None:
        f = _finding(seeded, "F-DEMQ1")
        out = apply_resolution(
            seeded,
            finding=f,
            action="DISMISSED",
            reason="  Validated upstream\n by the schema layer  ",
            actor="user:alice",
            via="api",
        )
        seeded.commit()
        assert out.status.value == "DISMISSED"
        assert out.previous_status.value == "OPEN"
        res = seeded.get(Resolution, out.resolution.id)
        assert res.reason == "Validated upstream by the schema layer"  # whitespace collapsed
        assert res.resolved_by == "user:alice" and res.via == "api"
        assert seeded.get(FindingState, f.id).status == "DISMISSED"
        event = seeded.scalar(
            select(AuditEvent).where(
                AuditEvent.action == "finding_dismissed", AuditEvent.entity_id == str(f.id)
            )
        )
        assert event is not None
        assert event.actor == "user:alice"
        assert event.payload["reason"] == res.reason
        assert event.payload["previous_status"] == "OPEN"
        assert event.payload["resolution_id"] == res.id

    @pytest.mark.parametrize("reason", [None, "", "  ", "ok"])
    def test_reason_is_mandatory(self, seeded, reason) -> None:
        f = _finding(seeded, "F-DEMQ1")
        with pytest.raises(ResolutionError) as exc:
            apply_resolution(
                seeded, finding=f, action="DISMISSED", reason=reason, actor="user:a", via="api"
            )
        assert exc.value.code == "REASON_REQUIRED" and exc.value.http_status == 400

    def test_reason_length_capped(self, seeded) -> None:
        f = _finding(seeded, "F-DEMQ1")
        with pytest.raises(ResolutionError) as exc:
            apply_resolution(
                seeded, finding=f, action="RESOLVED", reason="x" * 1001, actor="u", via="api"
            )
        assert exc.value.code == "REASON_TOO_LONG"

    def test_unknown_action_rejected(self, seeded) -> None:
        f = _finding(seeded, "F-DEMQ1")
        with pytest.raises(ResolutionError) as exc:
            apply_resolution(
                seeded, finding=f, action="MERGED", reason="because", actor="u", via="api"
            )
        assert exc.value.code == "INVALID_RESOLUTION"

    def test_transitions_and_reopen(self, seeded) -> None:
        f = _finding(seeded, "F-DEMQ2")
        apply_resolution(seeded, finding=f, action="RESOLVED", reason="fixed", actor="u", via="api")
        with pytest.raises(ResolutionError) as exc:
            apply_resolution(
                seeded, finding=f, action="DISMISSED", reason="change mind", actor="u", via="api"
            )
        assert exc.value.http_status == 409
        apply_resolution(
            seeded, finding=f, action="REOPENED", reason="regressed", actor="u", via="api"
        )
        assert current_status(seeded, f.id).value == "OPEN"
        with pytest.raises(ResolutionError) as exc:
            apply_resolution(
                seeded, finding=f, action="REOPENED", reason="again", actor="u", via="api"
            )
        assert exc.value.code == "INVALID_TRANSITION"
        history = seeded.scalars(
            select(Resolution.resolution).where(Resolution.finding_id == f.id)
        ).all()
        assert history == ["RESOLVED", "REOPENED"]

    def test_gate_rejected_finding_not_actionable(self, seeded) -> None:
        f = _finding(seeded, "F-DEMR1")
        with pytest.raises(ResolutionError) as exc:
            apply_resolution(
                seeded, finding=f, action="DISMISSED", reason="noise", actor="u", via="api"
            )
        assert exc.value.http_status == 422


class TestLearningsFeedback:
    def _repeat_candidate(self, f: Finding) -> GatedFinding:
        draft = FindingDraft(
            file_path=f.file_path,
            line_start=f.line_start + 2,  # the same issue, shifted slightly on the next push
            line_end=f.line_end + 2,
            category=f.category,
            severity=f.severity,
            title=f.title,
            description="same claim again",
            confidence=0.8,
        )
        return GatedFinding(draft=draft, external_key="F-NEXT1")

    def _repo_id(self, session, f: Finding) -> int:
        from ido.db.models import Review

        review = session.get(Review, f.review_id)
        return session.get(PullRequest, review.pull_request_id).repository_id

    def test_dismissal_suppresses_repeat_and_reopen_forgets(self, seeded) -> None:
        f = _finding(seeded, "F-DEMQ1")
        repo_id = self._repo_id(seeded, f)
        candidate = self._repeat_candidate(f)
        assert find_suppression(seeded, repository_id=repo_id, g=candidate) is None

        out = apply_resolution(
            seeded, finding=f, action="FALSE_POSITIVE", reason="validated", actor="u", via="api"
        )
        assert out.learning_id is not None
        learning = seeded.get(Learning, out.learning_id)
        assert learning.source == "human" and learning.source_ref == "F-DEMQ1"
        hit = find_suppression(seeded, repository_id=repo_id, g=candidate)
        assert hit is not None and hit.learning_id == out.learning_id

        apply_resolution(
            seeded, finding=f, action="REOPENED", reason="was real", actor="u", via="api"
        )
        assert find_suppression(seeded, repository_id=repo_id, g=candidate) is None

    def test_resolved_does_not_teach(self, seeded) -> None:
        f = _finding(seeded, "F-DEMQ2")
        out = apply_resolution(
            seeded, finding=f, action="RESOLVED", reason="fixed it", actor="u", via="api"
        )
        assert out.learning_id is None


class TestAppendOnly:
    def test_audit_event_update_refused(self, seeded) -> None:
        event = seeded.scalar(select(AuditEvent).limit(1))
        event.action = "tampered"
        with pytest.raises(AppendOnlyViolation):
            seeded.flush()
        seeded.rollback()

    def test_audit_event_delete_refused(self, seeded) -> None:
        event = seeded.scalar(select(AuditEvent).limit(1))
        seeded.delete(event)
        with pytest.raises(AppendOnlyViolation):
            seeded.flush()
        seeded.rollback()

    def test_resolution_update_refused(self, seeded) -> None:
        res = seeded.scalar(select(Resolution).limit(1))
        res.reason = "rewritten history"
        with pytest.raises(AppendOnlyViolation):
            seeded.flush()
        seeded.rollback()


class TestDemoSeed:
    def test_seed_is_idempotent_and_labelled(self, db_session) -> None:
        first = seed_demo(db_session)
        db_session.commit()
        second = seed_demo(db_session)
        assert "written" in first and "already present" in second
        from ido.db.models import Repository

        repos = db_session.scalars(select(Repository)).all()
        assert {r.full_name for r in repos} == {"ido-demo/payments-api", "ido-demo/web-frontend"}
        assert all(r.config.get("demo") for r in repos)
        assert len(db_session.scalars(select(Resolution)).all()) == 3

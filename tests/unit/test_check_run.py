"""GitHub check run per review (APPROVAL P0-5): title, conclusion policy, annotations."""

from __future__ import annotations

import json
import uuid

import httpx
import pytest

from ido.github.client import GitHubClient, GitHubError
from ido.github.fake import FakeGitHubClient
from ido.llm.schema import FindingDraft
from ido.review.check_run import build_check_run, check_title, publish_check_run
from ido.review.poster import CLEAN_LINE, Receipt
from ido.verify.gate import GatedFinding


def _g(severity: str = "high", **kw) -> GatedFinding:
    base = dict(
        file_path="app/a.py",
        line_start=3,
        line_end=5,
        category="security",
        severity=severity,
        title=f"A {severity} bug",
        description="Explains <b>why</b> @owner",
        evidence=[],
        suggested_fix="",
        confidence=0.9,
    )
    base.update(kw)
    return GatedFinding(draft=FindingDraft(**base), external_key="F-AAAAA", gate_status="passed")


class _Session:
    def __init__(self) -> None:
        self.added: list = []

    def add(self, obj) -> None:
        self.added.append(obj)


class _Job:
    id = uuid.UUID("12345678-1234-5678-1234-567812345678")


class TestBuild:
    def test_titles(self) -> None:
        assert check_title({"critical": 0, "high": 0, "medium": 0, "low": 0}) == "Ido: no issues"
        assert check_title({"critical": 0, "high": 1, "medium": 1, "low": 0}) == (
            "Ido: 2 issues (1 high)"
        )
        assert check_title({"critical": 0, "high": 0, "medium": 0, "low": 1}) == (
            "Ido: 1 issue (1 low)"
        )

    def test_clean_is_success(self) -> None:
        check = build_check_run([], receipt=Receipt(0, 0.004, "m", 9))
        assert check.conclusion == "success"
        assert CLEAN_LINE in check.summary and "0 findings · cost $0.004" in check.summary
        assert "annotations" not in check.output()

    @pytest.mark.parametrize(
        ("severities", "fail_on", "conclusion"),
        [
            (["high", "medium"], "critical", "neutral"),  # default: failure only on critical
            (["critical"], "critical", "failure"),
            (["high"], "high", "failure"),
            (["medium"], "high", "neutral"),
            (["low"], "low", "failure"),
            (["critical"], "never", "neutral"),
        ],
    )
    def test_conclusion_by_threshold(
        self, severities: list[str], fail_on: str, conclusion: str
    ) -> None:
        check = build_check_run([_g(s) for s in severities], fail_on=fail_on)
        assert check.conclusion == conclusion

    def test_bad_threshold_rejected(self) -> None:
        with pytest.raises(ValueError):
            build_check_run([_g()], fail_on="urgent")

    def test_annotations(self) -> None:
        check = build_check_run([_g("critical"), _g("high"), _g("low")], fail_on="critical")
        anns = check.output()["annotations"]
        assert [a["annotation_level"] for a in anns] == ["failure", "warning", "notice"]
        assert anns[0]["path"] == "app/a.py"
        assert (anns[0]["start_line"], anns[0]["end_line"]) == (3, 5)
        assert anns[0]["title"] == "critical: A critical bug"
        assert "<b>" not in anns[0]["message"] and "@owner" not in anns[0]["message"]

    def test_annotations_capped_at_50(self) -> None:
        check = build_check_run([_g("low") for _ in range(60)])
        assert len(check.annotations) == 50
        assert check.title == "Ido: 60 issues (60 low)"

    def test_summary_lists_counts_and_policy(self) -> None:
        check = build_check_run([_g("high"), _g("high")], fail_on="high")
        assert "| 🟠 high | 2 |" in check.summary
        assert "fails on high and above" in check.summary


class TestPublish:
    def _publish(self, gh, *, enabled: bool = True, postable=None):
        session = _Session()
        resp = publish_check_run(
            session,  # type: ignore[arg-type]
            gh,
            job=_Job(),  # type: ignore[arg-type]
            repo_full_name="o/r",
            head_sha="abc123",
            postable=[_g("critical")] if postable is None else postable,
            receipt=Receipt(1, 0.01, "m", 5),
            enabled=enabled,
            fail_on="critical",
        )
        return resp, session

    def test_off_by_default_makes_no_call(self) -> None:
        gh = FakeGitHubClient()
        resp, session = self._publish(gh, enabled=False)
        assert resp is None and gh.calls == [] and session.added == []

    def test_creates_completed_check_on_head(self) -> None:
        gh = FakeGitHubClient()
        resp, session = self._publish(gh)
        assert resp == {"id": 77777777}
        call = gh.calls[0]
        assert call["op"] == "create_check_run"
        assert call["name"] == "Ido" and call["head_sha"] == "abc123"
        assert call["conclusion"] == "failure"
        assert call["output"]["title"] == "Ido: 1 issue (1 critical)"
        assert call["external_id"] == str(_Job.id)
        assert [e.action for e in session.added] == ["check_run_created"]

    def test_github_error_is_audited_not_raised(self) -> None:
        gh = FakeGitHubClient(check_run_error=GitHubError(403, "Resource not accessible"))
        resp, session = self._publish(gh)
        assert resp is None
        assert [e.action for e in session.added] == ["check_run_failed"]
        assert session.added[0].payload["status"] == 403


def test_client_payload() -> None:
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["json"] = json.loads(request.content)
        return httpx.Response(201, json={"id": 5})

    gh = GitHubClient(
        pat_token="t",
        base_url="https://fake.local",
        http=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    out = gh.create_check_run(
        "o/r",
        name="Ido",
        head_sha="abc",
        conclusion="neutral",
        output={"title": "Ido: no issues", "summary": "s"},
        external_id="job-1",
    )
    assert out == {"id": 5}
    assert seen["path"] == "/repos/o/r/check-runs"
    assert seen["json"] == {
        "name": "Ido",
        "head_sha": "abc",
        "status": "completed",
        "conclusion": "neutral",
        "output": {"title": "Ido: no issues", "summary": "s"},
        "external_id": "job-1",
    }


def test_settings_validate_threshold(monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import ValidationError

    from ido.core.config import Settings

    assert Settings().check_run_enabled is False
    assert Settings().check_run_fail_on == "critical"
    monkeypatch.setenv("IDO_CHECK_RUN_FAIL_ON", "urgent")
    with pytest.raises(ValidationError):
        Settings()


class TestIncompleteReviewNeverPasses:
    """Review of PR #47: GitHub branch protection treats `neutral` like `success`,
    so an incomplete review must conclude `failure` by default."""

    def test_default_is_failure_with_and_without_findings(self) -> None:
        empty = build_check_run([], incomplete=True)
        assert empty.conclusion == "failure"
        assert empty.title == "Ido: review incomplete"
        # a medium finding below fail_on=critical used to give `neutral`
        some = build_check_run([_g("medium")], incomplete=True)
        assert some.conclusion == "failure"
        assert some.title == "Ido: review incomplete, 1 issue (1 medium)"

    @pytest.mark.parametrize("choice", ["failure", "neutral", "action_required"])
    def test_setting_is_honoured(self, choice: str) -> None:
        assert build_check_run([], incomplete=True, incomplete_conclusion=choice).conclusion == (
            choice
        )

    def test_a_failing_finding_still_fails(self) -> None:
        run = build_check_run([_g("critical")], incomplete=True, incomplete_conclusion="neutral")
        assert run.conclusion == "failure"

    def test_bad_setting_is_refused(self) -> None:
        with pytest.raises(ValueError):
            build_check_run([], incomplete=True, incomplete_conclusion="success")

    def test_settings_default_and_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from ido.core.config import Settings

        assert Settings().check_incomplete_conclusion == "failure"
        monkeypatch.setenv("IDO_CHECK_INCOMPLETE_CONCLUSION", "action_required")
        assert Settings().check_incomplete_conclusion == "action_required"

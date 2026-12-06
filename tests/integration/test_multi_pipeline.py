"""Phase 4 multi pipeline: triage skip, verifier verdicts, judge, attribution.

The FakeLLM `selector` routes by system-prompt markers (triage/specialist/
verifier/judge), so threaded specialist calls stay deterministic.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from ido.db.models import (
    AuditEvent,
    Finding,
    GateCheck,
    JobStatus,
    PullRequest,
    Review,
    ReviewJob,
    ReviewStatus,
)
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from tests.integration.test_pipeline_flow import FILES, PULL, _seed

# --- scripted stage responses ------------------------------------------------

TRIAGE_CODE = {
    "pr_type": "code",
    "risk_areas": ["retry logic"],
    "run_specialists": ["correctness", "security"],
    "injection_flag": False,
}
TRIAGE_DOCS = {
    "pr_type": "docs",
    "risk_areas": [],
    "run_specialists": [],
    "injection_flag": False,
}

GOOD_FINDING = {
    "file_path": "src/retry.py",
    "line_start": 3,
    "line_end": 4,
    "category": "correctness",
    "severity": "high",
    "title": "Retry loop runs MAX_RETRIES + 1 times",
    "description": "range(0, MAX_RETRIES + 1) makes one attempt too many.",
    "evidence": ["for i in range(0, MAX_RETRIES + 1):"],
    "suggested_fix": "Use range(0, MAX_RETRIES).",
    "confidence": 0.92,
}
WEAK_FINDING = {
    "file_path": "src/retry.py",
    "line_start": 6,
    "line_end": 7,
    "category": "correctness",
    "severity": "medium",
    "title": "Continue could be clearer",
    "description": "The continue statement skips the rest of the loop body.",
    "evidence": ["continue"],
    "confidence": 0.7,  # above both floors (0.55 v1, 0.65 calibrated): the verifier must reject it
}


def _specialist_response(role: str) -> dict:
    if role == "correctness":
        return {"findings": [GOOD_FINDING], "injection_flag": False, "summary": "1 issue"}
    if role == "security":
        return {"findings": [WEAK_FINDING], "injection_flag": False, "summary": "1 nit"}
    return {"findings": [], "injection_flag": False, "summary": "clean"}


def _make_llm(*, docs: bool = False) -> FakeLLM:
    def selector(call: dict) -> dict:
        system = call["system"]
        if "TriageAgent" in system:
            return TRIAGE_DOCS if docs else TRIAGE_CODE
        if "SpecialistAgent" in system:
            m = re.search(r"Ido's (\w+) specialist", system)
            return _specialist_response(m.group(1) if m else "correctness")
        if "VerifierAgent" in system:
            keys = re.findall(r"### \d+\. (F-[A-Z0-9]{5})", call["user"])
            verdicts = []
            for i, _key in enumerate(keys, start=1):
                block = call["user"].split(f"### {i}.")[1].split("###")[0]
                verdict = "REJECTED" if "Continue could be clearer" in block else "CONFIRMED"
                verdicts.append(
                    {
                        "index": i,
                        "verdict": verdict,
                        "justification": (
                            "Style nit, not a defect."
                            if verdict == "REJECTED"
                            else "Re-derived the loop bound; the bug is real."
                        ),
                    }
                )
            return {"verdicts": verdicts}
        if "JudgeAgent" in system:
            keys = re.findall(r"- (F-[A-Z0-9]{5})", call["user"])
            return {
                "summary": "One real off-by-one in the retry loop.",
                "decisions": [
                    {"external_key": k, "post": True, "severity": "high", "soften": False}
                    for k in keys
                ],
            }
        raise AssertionError(f"unexpected LLM call: {system[:80]}")

    return FakeLLM(selector=selector)


def _run(db_session, monkeypatch: pytest.MonkeyPatch, llm: FakeLLM, **kw):
    monkeypatch.setenv("IDO_PIPELINE", "multi")
    from ido.core.config import get_settings

    get_settings.cache_clear()
    try:
        from ido.review.pipeline import run_pipeline

        job, pr, repo = _seed(db_session)
        fake_gh = FakeGitHubClient(pull=PULL, files=FILES)
        return (
            run_pipeline(
                db_session,
                job=job,
                pull_request=pr,
                repository=repo,
                llm=llm,
                github=fake_gh,
                repo_config=None,
                **kw,
            ),
            fake_gh,
        )
    finally:
        monkeypatch.delenv("IDO_PIPELINE")
        get_settings.cache_clear()


class TestMultiPipeline:
    def test_happy_path_verifier_judge_attribution(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        llm = _make_llm()
        result, fake_gh = _run(db_session, monkeypatch, llm)
        db_session.expire_all()

        # one CONFIRMED finding posted; the weak finding was REJECTED by G2
        assert result.posted is True
        assert result.posted_inline == 1

        findings = list(db_session.scalars(select(Finding)))
        assert len(findings) == 2
        by_title = {f.title: f for f in findings}
        good = by_title["Retry loop runs MAX_RETRIES + 1 times"]
        nit = by_title["Continue could be clearer"]
        assert good.gate_status == "passed"
        assert nit.gate_status == "rejected"
        assert "REJECTED" in (nit.gate_reason or {}).get("rejection", "")
        assert (good.evidence or {}).get("verifier", {}).get("verdict") == "CONFIRMED"

        # verifier check rows recorded for both findings
        checks = list(db_session.scalars(select(GateCheck)))
        g2 = [c for c in checks if c.check_name == "g2_verifier"]
        assert len(g2) == 2
        assert {c.result for c in g2} == {"pass", "fail"}

        # posted comment carries the verdict + justification
        post = next(c for c in fake_gh.calls if c["op"] == "post_review")
        assert "G2 CONFIRMED" in post["comments"][0]["body"]
        assert "Re-derived the loop bound" in post["comments"][0]["body"]
        # the posted finding records its own inline comment id (proof edits use it)
        review_id = next(iter(fake_gh.review_comments))
        (posted,) = fake_gh.review_comments[review_id]
        assert good.inline_comment_id == posted["id"] and nit.inline_comment_id is None

        # summary comes from the judge
        review = db_session.scalar(select(Review))
        assert "off-by-one" in review.summary
        assert review.models["pipeline"] == "multi"
        assert set(review.models["specialists"]) == {"correctness", "security"}
        assert (
            review.models["verifier"]["prompt_version"] == "v2"
        )  # verifier_v2.md is the default since quality v2
        assert review.models["judge"]["prompt_version"] == "v1"

        # full multi audit sequence
        actions = [a.action for a in db_session.scalars(select(AuditEvent).order_by(AuditEvent.id))]
        for expected in (
            "triage_completed",
            "specialists_completed",
            "gate_completed",
            "verifier_completed",
            "judge_completed",
            "review_posted",
        ):
            assert expected in actions

        job = db_session.scalar(select(ReviewJob))
        assert job.status == JobStatus.succeeded.value
        assert job.usage["total_tokens"] > 0  # aggregated across roles

    def test_docs_only_skips_specialists(self, db_session, monkeypatch: pytest.MonkeyPatch) -> None:
        llm = _make_llm(docs=True)
        result, fake_gh = _run(
            db_session,
            monkeypatch,
            llm,
        )
        db_session.expire_all()

        specialist_calls = [c for c in llm.calls if "SpecialistAgent" in c["system"]]
        assert specialist_calls == []  # cost control: specialists never called
        triage_calls = [c for c in llm.calls if "TriageAgent" in c["system"]]
        assert len(triage_calls) == 1

        actions = [a.action for a in db_session.scalars(select(AuditEvent))]
        assert "specialists_completed" in actions
        audit_row = db_session.scalars(
            select(AuditEvent).where(AuditEvent.action == "specialists_completed")
        ).first()
        assert audit_row.payload["drafts"] == 0
        review = db_session.scalar(select(Review))
        assert review.status == ReviewStatus.posted.value

    def test_plausible_softens_wording(self, db_session, monkeypatch: pytest.MonkeyPatch) -> None:
        def selector(call: dict) -> dict:
            system = call["system"]
            if "TriageAgent" in system:
                return TRIAGE_CODE
            if "SpecialistAgent" in system:
                m = re.search(r"Ido's (\w+) specialist", system)
                return _specialist_response(m.group(1) if m else "correctness")
            if "VerifierAgent" in system:
                keys = re.findall(r"### \d+\. (F-[A-Z0-9]{5})", call["user"])
                return {
                    "verdicts": [
                        {
                            "index": i,
                            "verdict": "PLAUSIBLE",
                            "justification": "Likely but needs caller context.",
                        }
                        for i, _ in enumerate(keys, start=1)
                    ]
                }
            if "JudgeAgent" in system:
                keys = re.findall(r"- (F-[A-Z0-9]{5})", call["user"])
                return {
                    "summary": "s",
                    "decisions": [{"external_key": k, "post": True, "soften": True} for k in keys],
                }
            raise AssertionError

        result, fake_gh = _run(db_session, monkeypatch, FakeLLM(selector=selector))
        db_session.expire_all()
        assert result.posted
        post = next(c for c in fake_gh.calls if c["op"] == "post_review")
        assert "Possible issue" in post["comments"][0]["body"]
        assert "G2 PLAUSIBLE" in post["comments"][0]["body"]

    def test_judge_budget_capped_by_code(self, db_session, monkeypatch: pytest.MonkeyPatch) -> None:
        # two confirmed findings; judge tries to post both; code caps at 1
        monkeypatch.setenv("IDO_REVIEW_MAX_INLINE_COMMENTS", "1")

        def selector(call: dict) -> dict:
            system = call["system"]
            if "TriageAgent" in system:
                return TRIAGE_CODE
            if "SpecialistAgent" in system:
                m = re.search(r"Ido's (\w+) specialist", system)
                role = m.group(1) if m else "correctness"
                if role == "correctness":
                    other = {
                        **GOOD_FINDING,
                        "line_start": 5,
                        "line_end": 6,
                        "title": "Second distinct defect in loop",
                    }
                    return {
                        "findings": [GOOD_FINDING, other],
                        "injection_flag": False,
                        "summary": "2",
                    }
                return {"findings": [], "injection_flag": False, "summary": "clean"}
            if "VerifierAgent" in system:
                keys = re.findall(r"### \d+\. (F-[A-Z0-9]{5})", call["user"])
                return {
                    "verdicts": [
                        {"index": i, "verdict": "CONFIRMED", "justification": "real"}
                        for i, _ in enumerate(keys, start=1)
                    ]
                }
            if "JudgeAgent" in system:
                keys = re.findall(r"- (F-[A-Z0-9]{5})", call["user"])
                return {
                    "summary": "s",
                    "decisions": [
                        {"external_key": k, "post": True, "severity": "high"} for k in keys
                    ],
                }
            raise AssertionError

        result, fake_gh = _run(db_session, monkeypatch, FakeLLM(selector=selector))
        assert result.posted_inline == 1  # code, not the model, enforced the cap

    def test_triage_failure_degrades_to_full_review(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Triage with no specialist picks on a code diff -> default to all."""
        from ido.llm.schema import LLMUsage, TriageOutput
        from ido.review.context import ReviewContext
        from ido.review.triage import TriageResult, selected_specialists

        def result_of(t: TriageOutput) -> TriageResult:
            return TriageResult(output=t, prompt_version="v1", usage=LLMUsage(model="fake"))

        class _Ctx(ReviewContext):
            def __init__(self) -> None:
                super().__init__(
                    repo_full_name="o/r",
                    pr_number=1,
                    title="t",
                    description="",
                    head_sha="a",
                )
                self.included = [object()]

        code = TriageOutput(pr_type="code", run_specialists=[])
        docs = TriageOutput(pr_type="docs", run_specialists=[])
        assert selected_specialists(result_of(code), _Ctx()) != []
        assert selected_specialists(result_of(docs), _Ctx()) == []


class TestLearningsSuppressRepeat:
    def test_rejected_finding_suppressed_on_next_commit(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """DoD: a verifier-rejected FP is remembered and visibly suppressed
        when the same finding reappears on the next commit."""
        from tests.integration.test_pipeline_flow import _pull_with_sha

        monkeypatch.setenv("IDO_PIPELINE", "multi")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        try:
            from ido.review.pipeline import run_pipeline

            job, pr, repo = _seed(db_session)

            def selector(call: dict) -> dict:
                system = call["system"]
                if "TriageAgent" in system:
                    return TRIAGE_CODE
                if "SpecialistAgent" in system:
                    m = re.search(r"Ido's (\w+) specialist", system)
                    role = m.group(1) if m else "correctness"
                    return _specialist_response(role)
                if "VerifierAgent" in system:
                    keys = re.findall(r"### \d+\. (F-[A-Z0-9]{5})", call["user"])
                    verdicts = []
                    for i, _key in enumerate(keys, start=1):
                        block = call["user"].split(f"### {i}.")[1].split("###")[0]
                        verdict = (
                            "REJECTED" if "Continue could be clearer" in block else "CONFIRMED"
                        )
                        verdicts.append(
                            {"index": i, "verdict": verdict, "justification": "not a real defect"}
                        )
                    return {"verdicts": verdicts}
                if "JudgeAgent" in system:
                    keys = re.findall(r"- (F-[A-Z0-9]{5})", call["user"])
                    return {
                        "summary": "s",
                        "decisions": [
                            {"external_key": k, "post": True, "severity": "high"} for k in keys
                        ],
                    }
                raise AssertionError(f"unexpected call: {system[:60]}")

            llm = FakeLLM(selector=selector)
            # run 1 at the original head: weak finding is REJECTED by G2
            gh1 = FakeGitHubClient(pull=PULL, files=FILES)
            run_pipeline(
                db_session,
                job=job,
                pull_request=pr,
                repository=repo,
                llm=llm,
                github=gh1,
            )
            from sqlalchemy import select

            from ido.db.models import Learning

            learnings = list(db_session.scalars(select(Learning)))
            assert len(learnings) == 1  # the weak finding was remembered

            # run 2 at a NEW commit: same weak finding reappears
            monkeypatch.setenv("IDO_PIPELINE", "multi")
            job2 = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha="bbb222ddd")
            db_session.add(job2)
            db_session.commit()
            pr2 = db_session.get(PullRequest, pr.id)
            gh2 = FakeGitHubClient(pull=_pull_with_sha("bbb222ddd"), files=FILES)
            run_pipeline(
                db_session,
                job=job2,
                pull_request=pr2,
                repository=repo,
                llm=llm,
                github=gh2,
            )
            db_session.expire_all()

            # the repeat was suppressed BEFORE the verifier saw it
            actions = [
                a.action
                for a in db_session.scalars(select(AuditEvent).where(AuditEvent.job_id == job2.id))
            ]
            assert "learnings_suppressed" in actions
            findings2 = [
                f
                for f in db_session.scalars(select(Finding))
                if f.title == "Continue could be clearer"
            ]
            assert len(findings2) == 2  # once per run, both stored
            second = max(findings2, key=lambda f: f.id)
            assert second.gate_status == "rejected"
            assert "learned suppression" in second.gate_reason["rejection"]
            g2_rows = [
                c for c in db_session.scalars(select(GateCheck)) if c.check_name == "learnings"
            ]
            assert len(g2_rows) == 1
        finally:
            monkeypatch.delenv("IDO_PIPELINE")
            get_settings.cache_clear()


class TestInjectionNote:
    """The PR note about instruction-like text appears only when the deterministic scan of the
    PR title/description finds it, never because a model flagged ordinary code (13 Nov live run)."""

    def test_model_flag_alone_does_not_post_the_note(
        self, db_session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import tests.integration.test_multi_pipeline as mod

        original = mod._specialist_response

        def flagged(role: str) -> dict:
            out = dict(original(role))
            out["injection_flag"] = True
            return out

        monkeypatch.setattr(mod, "_specialist_response", flagged)
        result, fake_gh = _run(db_session, monkeypatch, _make_llm())
        assert result.posted is True
        bodies = [c["body"] for c in fake_gh.calls if c["op"] == "post_review"]
        assert bodies and all("Instruction-like content" not in b for b in bodies)
        # the model's flag is still recorded for the audit trail
        events = [
            a for a in db_session.scalars(select(AuditEvent)) if a.action == "specialists_completed"
        ]
        assert events and events[-1].payload["model_injection_flag"] is True

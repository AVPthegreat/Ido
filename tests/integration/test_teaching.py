"""Teaching mode end to end with a fake LLM and a fake GitHub: the prompts switch,
comments teach instead of fixing (even when the model writes the fix anyway),
the evidence gate stays as strict, /ido fix is the instructor's call, and the
faculty view is scoped, aggregated and exportable. No network, no paid calls."""

from __future__ import annotations

import csv
import io
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from ido.db.models import (
    AuditEvent,
    Finding,
    FixRequest,
    GateCheck,
    Installation,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
    utcnow_naive,
)
from ido.db.models_human import FindingState, Resolution
from ido.db.models_outcomes import FindingOutcome
from ido.fixes.commands import IdoCommand
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM
from ido.repo_config import parse_repo_config
from ido.teaching.comments import WITHHELD_NOTE, has_long_code
from ido.teaching.config import clear_org_cache
from tests.integration.test_multi_pipeline import TRIAGE_CODE
from tests.integration.test_pipeline_flow import FILES, PULL, _seed

FULL_FIX = (
    "```python\n"
    "def run(task):\n"
    "    for i in range(0, MAX_RETRIES):\n"
    "        try:\n"
    "            return task()\n"
    "        except Exception:\n"
    "            continue\n"
    "```"
)

TEACH_FINDING = {
    "file_path": "src/retry.py",
    "line_start": 3,
    "line_end": 4,
    "category": "correctness",
    "severity": "high",
    "title": "Off-by-one: retry loop runs MAX_RETRIES + 1 times",
    # a model that ignored the teaching instructions and pasted the whole fix
    "description": "The loop makes one attempt too many. Corrected version:\n" + FULL_FIX,
    "evidence": ["for i in range(0, MAX_RETRIES + 1):"],
    "suggested_fix": FULL_FIX,
    "confidence": 0.92,
}
BAD_ANCHOR = {
    **TEACH_FINDING,
    "line_start": 500,
    "line_end": 600,
    "title": "SQL injection somewhere imaginary",
    "evidence": ["cursor.execute(q)"],
}
RESPONSE = {"findings": [TEACH_FINDING, BAD_ANCHOR], "injection_flag": False, "summary": "1 issue"}

PULL_WITH_TOPICS = {
    **PULL,
    "head": {**PULL["head"], "repo": {"full_name": "org/repo"}},
    "base": {**PULL["base"], "repo": {"full_name": "org/repo", "topics": ["batch-cse-a"]}},
}


@pytest.fixture(autouse=True)
def _org_cache():
    clear_org_cache()
    yield
    clear_org_cache()


def _single(db_session, cfg_text: str, monkeypatch, response=RESPONSE):
    monkeypatch.setenv("IDO_DASHBOARD_PUBLIC_URL", "https://ido.example.edu")
    from ido.core.config import get_settings

    get_settings.cache_clear()
    from ido.review.pipeline import run_pipeline

    job, pr, repo = _seed(db_session)
    gh = FakeGitHubClient(pull=PULL_WITH_TOPICS, files=FILES)
    llm = FakeLLM([response])
    run_pipeline(
        db_session,
        job=job,
        pull_request=pr,
        repository=repo,
        llm=llm,
        github=gh,
        repo_config=parse_repo_config(cfg_text),
    )
    post = next(c for c in gh.calls if c["op"] == "post_review")
    return post, llm, repo


class TestTeachingReview:
    def test_prompt_comment_and_storage(self, db_session, monkeypatch) -> None:
        post, llm, repo = _single(db_session, "mode: teaching\nlevel: beginner\n", monkeypatch)

        system = llm.calls[0]["system"]
        assert "## Teaching mode" in system and "beginner" in system
        # the evidence gate is unchanged: the bad-anchor finding is not posted
        assert len(post["comments"]) == 1
        body = post["comments"][0]["body"]
        assert "**⚠️ HIGH · correctness**" in body  # severity label stays
        assert "**Concept: Off-by-one errors.**" in body
        assert "[Learn more](https://ido.example.edu/#/concepts/off-by-one)" in body
        assert "**Why this matters**" in body
        # the "hint" was the full fix: withheld, the concept's guiding question instead
        assert "**Think about it**: Count by hand" in body
        assert "> for i in range(0, MAX_RETRIES + 1):" in body  # still points at real code
        # the full fix the model wrote never reaches the student
        assert not has_long_code(body)
        assert "return task()" not in body and WITHHELD_NOTE in body
        assert "Only your instructor can ask Ido for the full fix" in body
        assert "Teaching mode (beginner)" in post["body"]
        assert "Off-by-one errors" in post["body"]

        f = db_session.scalar(select(Finding).where(Finding.gate_status == "passed"))
        assert f.evidence["teaching"] == {"concept": "off-by-one", "level": "beginner"}
        assert not has_long_code(f.suggested_fix) and not has_long_code(f.description)
        check = db_session.scalar(
            select(GateCheck).where(
                GateCheck.finding_id == f.id, GateCheck.check_name == "teaching_code_withheld"
            )
        )
        assert check is not None and check.detail == {"blocks": 2}
        rejected = db_session.scalar(
            select(Finding).where(Finding.title == "SQL injection somewhere imaginary")
        )
        assert rejected.gate_status == "rejected"
        review = db_session.scalar(select(Review))
        assert review.models["reviewer"]["prompt_version"].endswith("+teach-v1")
        db_session.refresh(repo)
        snap = repo.config["teaching"]
        assert snap["mode"] == "teaching" and snap["topic_batch"] == "cse-a"

    def test_a_real_hint_is_shown(self, db_session, monkeypatch) -> None:
        hinted = {
            **TEACH_FINDING,
            "description": "range(0, n + 1) yields n + 1 values, so the task can run 4 times.",
            "suggested_fix": "Which value does `range` stop at? Count the attempts by hand.",
        }
        post, _, _ = _single(
            db_session,
            "mode: teaching\nconcepts_link_base: https://learn.example.edu/c/\n",
            monkeypatch,
            response={"findings": [hinted], "injection_flag": False, "summary": ""},
        )
        body = post["comments"][0]["body"]
        assert "**Hint**: Which value does `range` stop at?" in body
        assert WITHHELD_NOTE not in body
        assert "[Learn more](https://learn.example.edu/c/off-by-one)" in body

    def test_review_mode_is_unchanged(self, db_session, monkeypatch) -> None:
        post, llm, repo = _single(db_session, "", monkeypatch)
        assert "Teaching mode" not in llm.calls[0]["system"]
        body = post["comments"][0]["body"]
        assert "Concept:" not in body and "**Suggested fix**" in body
        assert "Teaching mode" not in post["body"]
        db_session.refresh(repo)
        assert "teaching" not in (repo.config or {})

    def test_leaving_teaching_mode_updates_the_snapshot(self, db_session, monkeypatch) -> None:
        _, _, repo = _single(db_session, "mode: teaching\n", monkeypatch)
        from ido.teaching.config import save_snapshot

        save_snapshot(repo, None, None)
        assert repo.config["teaching"] == {"mode": "review"}

    def test_multi_pipeline_specialists_teach_verifier_unchanged(
        self, db_session, monkeypatch
    ) -> None:
        import re

        def selector(call: dict) -> dict:
            system = call["system"]
            if "TriageAgent" in system:
                return TRIAGE_CODE
            if "SpecialistAgent" in system:
                role = re.search(r"Ido's (\w+) specialist", system).group(1)
                if role == "correctness":
                    return {"findings": [TEACH_FINDING], "injection_flag": False, "summary": "x"}
                return {"findings": [], "injection_flag": False, "summary": "clean"}
            if "VerifierAgent" in system:
                return {"verdicts": [{"index": 1, "verdict": "CONFIRMED", "justification": "ok"}]}
            if "JudgeAgent" in system:
                keys = re.findall(r"- (F-[A-Z0-9]{5})", call["user"])
                return {
                    "summary": "Fixed code:\n" + FULL_FIX,
                    "decisions": [{"external_key": k, "post": True} for k in keys],
                }
            raise AssertionError(system[:60])

        monkeypatch.setenv("IDO_PIPELINE", "multi")
        from ido.core.config import get_settings

        get_settings.cache_clear()
        from ido.review.pipeline import run_pipeline

        job, pr, repo = _seed(db_session)
        gh = FakeGitHubClient(pull=PULL_WITH_TOPICS, files=FILES)
        llm = FakeLLM(selector=selector)
        run_pipeline(
            db_session,
            job=job,
            pull_request=pr,
            repository=repo,
            llm=llm,
            github=gh,
            repo_config=parse_repo_config("mode: teaching\nlevel: advanced\n"),
        )
        systems = [c["system"] for c in llm.calls]
        specialists = [s for s in systems if "SpecialistAgent" in s]
        assert specialists and all("## Teaching mode" in s for s in specialists)
        others = [s for s in systems if "SpecialistAgent" not in s]
        assert others and not any("## Teaching mode" in s for s in others)
        post = next(c for c in gh.calls if c["op"] == "post_review")
        assert len(post["comments"]) == 1
        assert "Concept: Off-by-one errors" in post["comments"][0]["body"]
        assert not has_long_code(post["comments"][0]["body"])
        assert not has_long_code(post["body"])  # the judge's summary is checked too


# --- /ido fix in teaching mode ------------------------------------------------------

LIVE_PULL = {
    **PULL,
    "head": {**PULL["head"], "repo": {"full_name": "org/repo"}},
    "base": {**PULL["base"], "repo": {"full_name": "org/repo"}},
}


@pytest.fixture
def seeded(db_session, monkeypatch):
    monkeypatch.setattr("ido.fixes.service.enqueue_fix_request", lambda fix_id: None)
    from ido.review.pipeline import run_pipeline

    job, pr, repo = _seed(db_session)
    run_pipeline(
        db_session,
        job=job,
        pull_request=pr,
        repository=repo,
        llm=FakeLLM([RESPONSE]),
        github=FakeGitHubClient(pull=LIVE_PULL, files=FILES),
        repo_config=parse_repo_config("mode: teaching\n"),
    )
    finding = db_session.scalar(select(Finding).where(Finding.gate_status == "passed"))
    pr.author_login = "alice"
    db_session.commit()
    return pr, repo, finding


def _gh(ido_yml: str, org_yml: str | None = None) -> FakeGitHubClient:
    contents = {".ido.yml": ido_yml}
    gh = FakeGitHubClient(pull=LIVE_PULL, files=FILES, file_contents=contents)
    if org_yml is not None:
        # FakeGitHubClient keys by path only; route the org file by repository
        base = gh.get_file_contents

        def get(repo_full_name, path, ref=""):
            if repo_full_name.endswith("/.github"):
                return org_yml
            return base(repo_full_name, path, ref)

        gh.get_file_contents = get  # type: ignore[method-assign]
    for login in ("alice", "prof", "ta"):
        gh._permissions[login] = "write"  # noqa: SLF001 - students own their repos
    return gh


def _fix(db_session, gh, pr, repo, finding, who: str) -> dict:
    from ido.fixes.service import handle_fix_command

    return handle_fix_command(
        db_session,
        gh,
        command=IdoCommand(name="fix", target=finding.external_key),
        repository=repo,
        pr=pr,
        commenter=who,
    )


class TestFixGate:
    def test_student_writer_refused_instructor_allowed(self, db_session, seeded) -> None:
        pr, repo, finding = seeded
        gh = _gh("mode: teaching\n")
        out = _fix(db_session, gh, pr, repo, finding, "alice")
        assert out == {"status": "refused", "reason": "teaching"}
        note = next(c for c in gh.calls if c["op"] == "post_issue_comment")
        assert "only an instructor can ask for the full fix" in note["body"]
        assert db_session.scalar(select(FixRequest)) is None
        actions = [a.action for a in db_session.scalars(select(AuditEvent))]
        assert "fix_teaching_locked" in actions

        out = _fix(db_session, gh, pr, repo, finding, "prof")
        assert out["status"] == "enqueued"

    def test_instructor_list_and_reveal_window(self, db_session, seeded) -> None:
        pr, repo, finding = seeded
        gh = _gh("mode: teaching\ninstructors: [prof]\nreveal_fix_after: 24\n")
        assert _fix(db_session, gh, pr, repo, finding, "ta")["reason"] == "teaching"
        finding.created_at = utcnow_naive() - timedelta(hours=30)
        db_session.commit()
        assert _fix(db_session, gh, pr, repo, finding, "alice")["status"] == "enqueued"

    def test_organisation_settings_beat_a_student_edited_repo_file(
        self, db_session, seeded
    ) -> None:
        pr, repo, finding = seeded
        # the student switched teaching off and named themself instructor
        gh = _gh("mode: review\n", org_yml="mode: teaching\ninstructors: [prof]\n")
        assert _fix(db_session, gh, pr, repo, finding, "alice")["reason"] == "teaching"

    def test_non_writer_still_refused_as_before(self, db_session, seeded) -> None:
        pr, repo, finding = seeded
        gh = _gh("mode: teaching\n")
        assert _fix(db_session, gh, pr, repo, finding, "outsider")["reason"] == "unauthorized"

    def test_review_mode_fix_unchanged(self, db_session, seeded) -> None:
        pr, repo, finding = seeded
        gh = _gh("")
        assert _fix(db_session, gh, pr, repo, finding, "alice")["status"] == "enqueued"


# --- faculty view and glossary API ---------------------------------------------------


@pytest.fixture
def api(db_session):
    from ido.api.app import app
    from ido.api.v1.ratelimit import limiter

    limiter.reset()
    with TestClient(app) as c:
        yield c, db_session
    limiter.reset()


def _key(s, login: str, role: str, repos=None) -> dict[str, str]:
    from ido.api.v1.auth import create_api_key, create_user

    user = create_user(s, login, role, repos)
    _, token = create_api_key(s, user)
    s.commit()
    return {"Authorization": f"Bearer {token}"}


_N = iter(range(1, 100_000))


def _repo(s, name: str, *, teaching: dict | None, inst_id: int = 1) -> Repository:
    inst = s.scalar(select(Installation).where(Installation.installation_id == inst_id))
    if inst is None:
        inst = Installation(installation_id=inst_id, account_login=name.split("/")[0])
        s.add(inst)
        s.flush()
    repo = Repository(
        github_repo_id=next(_N),
        installation_id=inst.id,
        full_name=name,
        config={"teaching": teaching} if teaching else {},
    )
    s.add(repo)
    s.flush()
    return repo


def _pr(s, repo: Repository, author: str) -> PullRequest:
    pr = PullRequest(repository_id=repo.id, number=next(_N), head_sha="a" * 40, author_login=author)
    s.add(pr)
    s.flush()
    return pr


def _finding(s, pr, concept: str | None, *, outcome=None, human=None, age_days=0, posted=True):
    n = next(_N)
    job = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha="a" * 40)
    s.add(job)
    s.flush()
    review = Review(
        review_job_id=job.id,
        pull_request_id=pr.id,
        commit_sha=f"{n:040d}",
        status="posted",
        created_at=utcnow_naive() - timedelta(days=age_days),
    )
    s.add(review)
    s.flush()
    ev: dict = {"quotes": ["x"]}
    if concept:
        ev["teaching"] = {"concept": concept, "level": "beginner"}
    f = Finding(
        review_id=review.id,
        external_key=f"F-Q{n:04d}",
        category="security",
        severity="high",
        file_path="a.py",
        line_start=1,
        line_end=1,
        title=f"t{n}",
        evidence=ev,
        comment_id=1000 + n if posted else None,
    )
    s.add(f)
    s.flush()
    if outcome:
        s.add(FindingOutcome(finding_id=f.id, outcome=outcome))
    if human:
        r = Resolution(
            finding_id=f.id, resolution=human, previous_status="OPEN", reason="r", resolved_by="u"
        )
        s.add(r)
        s.flush()
        s.add(FindingState(finding_id=f.id, status=human, last_resolution_id=r.id))
    return f


TEACH = {"mode": "teaching", "level": "beginner", "batch": "cse-a", "batches": {"carol": "cse-b"}}


def _seed_class(s) -> None:
    cls = _repo(s, "uni/cs101", teaching=TEACH)
    other = _repo(s, "uni/cs102", teaching={"mode": "teaching", "topic_batch": "cse-c"})
    _repo(s, "uni/website", teaching=None)  # review mode: never in the faculty view
    plain = s.scalar(select(Repository).where(Repository.full_name == "uni/website"))
    # alice: SQL injection in two PRs (a repeat), early ones ignored, later ones fixed
    a1, a2, a3 = _pr(s, cls, "alice"), _pr(s, cls, "alice"), _pr(s, cls, "alice")
    _finding(s, a1, "sql-injection", outcome="ignored", age_days=80)
    _finding(s, a1, "xss", outcome="ignored", age_days=80)
    _finding(s, a2, "sql-injection", outcome="ignored", age_days=70)
    _finding(s, a3, "off-by-one", outcome="fixed", age_days=5)
    _finding(s, a3, "null-handling", human="RESOLVED", age_days=5)
    _finding(s, a3, "error-handling", outcome="fixed", age_days=4)
    _finding(s, a3, "xss", posted=False, age_days=4)  # never posted: not counted
    # bob: one finding, legacy (no concept label: category fallback)
    _finding(s, _pr(s, cls, "bob"), None, outcome="fixed")
    # carol: mapped to batch cse-b in a shared repository
    _finding(s, _pr(s, cls, "Carol"), "race-condition")
    # dave works in another teaching repository
    _finding(s, _pr(s, other, "dave"), "xss", outcome="fixed")
    _finding(s, _pr(s, plain, "erin"), "xss")
    _finding(s, _pr(s, cls, "alice"), "xss", age_days=400)  # outside every window
    s.commit()


class TestFacultyView:
    def test_aggregates_repeats_and_trend(self, api) -> None:
        c, s = api
        _seed_class(s)
        h = _key(s, "prof", "REVIEWER")
        r = c.get("/api/v1/teaching/overview", headers=h, params={"days": 90})
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["scope"] == "all"
        names = [x["fullName"] for x in data["repositories"]]
        assert names == ["uni/cs101", "uni/cs102"]  # the review-mode repository is excluded
        assert data["options"]["batches"] == ["cse-a", "cse-b", "cse-c"]
        assert data["options"]["repositories"] == ["uni/cs101", "uni/cs102"]
        assert data["options"]["installations"][0]["account"] == "uni"
        students = {x["login"]: x for x in data["students"]}
        assert set(students) == {"alice", "bob", "Carol", "dave"}
        alice = students["alice"]
        assert alice["posted"] == 6 and alice["pullRequests"] == 3
        assert alice["repeatConcepts"] == ["sql-injection"]
        sqli = next(x for x in alice["concepts"] if x["concept"] == "sql-injection")
        assert sqli == {
            "concept": "sql-injection",
            "title": "SQL injection",
            "posted": 2,
            "pullRequests": 2,
            "repeat": True,
            "accepted": 0,
            "fixed": 0,
            "dismissed": 0,
            "rejected": 0,
            "ignored": 2,
            "open": 0,
        }
        assert alice["firstHalf"]["actedRate"] == 0.0
        assert alice["secondHalf"]["actedRate"] == 1.0
        assert alice["trend"] == "improving"
        assert alice["batches"] == ["cse-a"]
        assert students["Carol"]["batches"] == ["cse-b"]
        assert students["bob"]["concepts"][0]["concept"] == "input-validation"  # fallback
        assert students["bob"]["trend"] is None  # too little data to call a trend
        assert data["students"][0]["login"] == "alice"  # repeat mistakes sort first
        totals = {x["concept"]: x for x in data["concepts"]}
        assert totals["xss"]["students"] == 2 and totals["sql-injection"]["repeatStudents"] == 1

    def test_filters(self, api) -> None:
        c, s = api
        _seed_class(s)
        h = _key(s, "prof", "REVIEWER")
        by_batch = c.get("/api/v1/teaching/overview", headers=h, params={"batch": "cse-b"}).json()
        assert [x["login"] for x in by_batch["students"]] == ["Carol"]
        by_repo = c.get(
            "/api/v1/teaching/overview", headers=h, params={"repository": "uni/cs102"}
        ).json()
        assert [x["login"] for x in by_repo["students"]] == ["dave"]
        inst = s.scalar(select(Installation).where(Installation.installation_id == 1))
        other = c.get(
            "/api/v1/teaching/overview", headers=h, params={"installationId": inst.id + 999}
        ).json()
        assert other["students"] == [] and other["repositories"] == []

    def test_student_sees_only_their_own_pull_requests(self, api) -> None:
        c, s = api
        _seed_class(s)
        h = _key(s, "alice", "VIEWER")
        data = c.get("/api/v1/teaching/overview", headers=h).json()
        assert data["scope"] == "self"
        assert [x["login"] for x in data["students"]] == ["alice"]
        assert {x["concept"] for x in data["concepts"]} <= {
            "sql-injection",
            "xss",
            "off-by-one",
            "null-handling",
            "error-handling",
        }
        csv_text = c.get("/api/v1/teaching/overview/export", headers=h).text
        assert "bob" not in csv_text and "Carol" not in csv_text and "dave" not in csv_text

    def test_repository_allowlist_is_respected(self, api) -> None:
        c, s = api
        _seed_class(s)
        h = _key(s, "ta", "REVIEWER", ["uni/cs102"])
        data = c.get("/api/v1/teaching/overview", headers=h).json()
        assert data["scope"] == "repositories"
        assert [x["fullName"] for x in data["repositories"]] == ["uni/cs102"]
        assert [x["login"] for x in data["students"]] == ["dave"]
        # naming a repository outside the allowlist reveals nothing
        hidden = c.get(
            "/api/v1/teaching/overview", headers=h, params={"repository": "uni/cs101"}
        ).json()
        assert hidden["students"] == [] and hidden["repositories"] == []

    def test_csv_export(self, api) -> None:
        c, s = api
        _seed_class(s)
        h = _key(s, "prof", "REVIEWER")
        r = c.get("/api/v1/teaching/overview/export", headers=h)
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("text/csv")
        assert "attachment" in r.headers["content-disposition"]
        rows = list(csv.DictReader(io.StringIO(r.text)))
        sqli = next(x for x in rows if x["student"] == "alice" and x["concept"] == "sql-injection")
        assert sqli["repeat"] == "yes" and sqli["ignored"] == "2"
        assert sqli["student_trend"] == "improving" and sqli["batches"] == "cse-a"
        assert len([x for x in rows if x["student"] == "alice"]) == 5

    def test_auth_required(self, api) -> None:
        c, _ = api
        assert c.get("/api/v1/teaching/overview").status_code == 401
        assert c.get("/api/v1/teaching/overview/export").status_code == 401


class TestGlossaryApi:
    def test_public_list_and_detail(self, api) -> None:
        c, _ = api
        r = c.get("/api/v1/concepts")
        assert r.status_code == 200
        data = r.json()["data"]
        assert len(data) >= 25
        one = c.get("/api/v1/concepts/sql-injection").json()
        assert one["title"] == "SQL injection" and one["example"]["safer"]
        assert "CWE-89" in one["cwe"]
        assert c.get("/api/v1/concepts/nope").status_code == 404

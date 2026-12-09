"""Class insights: top repeated mistakes, the weekly timeline, tenant isolation of
both, the "hint is the fix" rule, and the offline showcase (examples/teaching-demo).
No network, no paid calls."""

from __future__ import annotations

import os
from datetime import date, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from ido.db.models import Installation
from ido.db.models_billing import Tenant, TenantMember
from ido.db.models_human import User
from tests.integration.test_teaching import (
    AUTHOR_IDS,
    CLASS,
    _finding,
    _key,
    _pr,
    _repo,
    _seed_class,
)

OVERVIEW = "/api/v1/teaching/overview"
SAMPLE = Path(__file__).resolve().parents[2] / "examples" / "teaching-demo"


@pytest.fixture
def api(db_session):
    from ido.api.app import app
    from ido.api.v1.ratelimit import limiter

    limiter.reset()
    with TestClient(app) as c:
        yield c, db_session
    limiter.reset()


def _weeks(days: int) -> int:
    today = date.today()
    start = today - timedelta(days=days - 1)
    monday = lambda d: d - timedelta(days=d.weekday())  # noqa: E731
    return (monday(today) - monday(start)).days // 7 + 1


class TestTopRepeatsAndTimeline:
    def test_faculty_sees_ranked_repeats_and_weeks(self, api) -> None:
        c, s = api
        _seed_class(s)
        h = _key(s, "prof", "REVIEWER", CLASS)
        data = c.get(OVERVIEW, headers=h, params={"days": 90}).json()
        assert data["topRepeats"] == [
            {
                "concept": "sql-injection",
                "title": "SQL injection",
                "repeatStudents": 1,
                "students": 1,
                "posted": 2,
                "logins": ["alice"],
                "moreLogins": 0,
            }
        ]
        sqli = next(x for x in data["concepts"] if x["concept"] == "sql-injection")
        assert sqli["repeatLogins"] == ["alice"]
        xss = next(x for x in data["concepts"] if x["concept"] == "xss")
        assert xss["repeatLogins"] == []

        weeks = data["timeline"]
        assert len(weeks) == _weeks(90)
        assert [w["weekStartUtc"] for w in weeks] == sorted(w["weekStartUtc"] for w in weeks)
        assert all(date.fromisoformat(w["weekStartUtc"]).weekday() == 0 for w in weeks)
        # every posted finding in the window lands in exactly one week
        assert sum(w["posted"] for w in weeks) == sum(st["posted"] for st in data["students"])
        # alice's second SQL-injection PR (70 days ago) is the class's only repeat
        assert sum(w["repeats"] for w in weeks) == 1
        week70 = date.today() - timedelta(days=70)
        rep = next(w for w in weeks if w["repeats"])
        assert rep["weekStartUtc"] == (week70 - timedelta(days=week70.weekday())).isoformat()
        assert rep["topConcepts"][0]["concept"] == "sql-injection"
        assert rep["students"] == 1 and rep["pullRequests"] == 1
        # empty weeks are present (a chart shows the gaps)
        assert any(w["posted"] == 0 and w["topConcepts"] == [] for w in weeks)

    def test_filters_apply_to_repeats_and_timeline(self, api) -> None:
        c, s = api
        _seed_class(s)
        h = _key(s, "prof", "REVIEWER", CLASS)
        data = c.get(OVERVIEW, headers=h, params={"batch": "cse-b"}).json()
        assert data["topRepeats"] == []
        assert sum(w["posted"] for w in data["timeline"]) == 1  # carol's one finding
        short = c.get(OVERVIEW, headers=h, params={"days": 30}).json()
        assert len(short["timeline"]) == _weeks(30)
        assert short["topRepeats"] == []  # alice's repeat is older than 30 days

    def test_empty_class_has_empty_insights(self, api) -> None:
        c, s = api
        _repo(s, "uni/cs101", teaching={"mode": "teaching"})
        s.commit()
        data = c.get(OVERVIEW, headers=_key(s, "prof", "REVIEWER", CLASS)).json()
        assert data["students"] == [] and data["topRepeats"] == []
        assert len(data["timeline"]) == _weeks(90)
        assert all(w["posted"] == 0 for w in data["timeline"])

    def test_repeat_logins_are_capped_with_a_count(self, api, monkeypatch) -> None:
        from ido.teaching import faculty

        assert faculty.MAX_REPEAT_LOGINS == 50
        monkeypatch.setattr(faculty, "MAX_REPEAT_LOGINS", 3)
        c, s = api
        repo = _repo(s, "uni/cs101", teaching={"mode": "teaching"})
        names = [f"stu{i}" for i in range(5)]
        for i, login in enumerate(names):
            for n in range(2):
                _finding(s, _pr(s, repo, login, gid=1000 + i), "sql-injection", age_days=5 + n)
        s.commit()
        data = c.get(OVERVIEW, headers=_key(s, "prof", "REVIEWER", ["uni/cs101"])).json()
        top = data["topRepeats"][0]
        assert top["repeatStudents"] == 5
        assert top["logins"] == ["stu0", "stu1", "stu2"] and top["moreLogins"] == 2
        concept = next(x for x in data["concepts"] if x["concept"] == "sql-injection")
        assert concept["repeatLogins"] == ["stu0", "stu1", "stu2"]
        assert concept["repeatLoginsMore"] == 2
        assert "stu3" not in str(data["topRepeats"]) and "stu3" not in str(data["concepts"])

    def test_csv_columns_unchanged(self, api) -> None:
        c, s = api
        _seed_class(s)
        r = c.get(f"{OVERVIEW}/export", headers=_key(s, "prof", "REVIEWER", CLASS))
        assert r.text.splitlines()[0].startswith("student,batches,repositories,concept")


class TestIsolation:
    def test_repository_allowlist_limits_repeats_and_timeline(self, api) -> None:
        c, s = api
        _seed_class(s)
        data = c.get(OVERVIEW, headers=_key(s, "ta", "REVIEWER", ["uni/cs102"])).json()
        assert data["topRepeats"] == []
        assert sum(w["posted"] for w in data["timeline"]) == 1  # dave only
        assert all(x["repeatLogins"] == [] for x in data["concepts"])
        assert "alice" not in str(data)

    def test_student_sees_only_their_own_repeats_and_weeks(self, api) -> None:
        c, s = api
        _seed_class(s)
        # a classmate repeats SQL injection too: the student must not see it
        cls_repo = next(r for r in _repos(s) if r.full_name == "uni/cs101")
        _finding(s, _pr(s, cls_repo, "bob"), "sql-injection", age_days=3)
        _finding(s, _pr(s, cls_repo, "bob"), "sql-injection", age_days=2)
        s.commit()
        h = _key(s, "alice", "VIEWER", gid=AUTHOR_IDS["alice"])
        data = c.get(OVERVIEW, headers=h).json()
        assert data["scope"] == "self"
        assert [r["logins"] for r in data["topRepeats"]] == [["alice"]]
        assert sum(w["posted"] for w in data["timeline"]) == data["students"][0]["posted"]
        assert "bob" not in str(data) and "Carol" not in str(data)

    def test_self_serve_colleges_never_see_each_other(self, api) -> None:
        """Two colleges on one server, each a self-serve team. An instructor of one
        who is a student in the other sees the first college's class only; the
        other college's students, repeats and weeks never appear."""
        c, s = api
        _seed_class(s)  # college A: installation 1, repositories uni/*
        b_repo = _repo(s, "tech/os101", teaching={"mode": "teaching", "batch": "os"}, inst_id=2)
        for n in range(2):
            _finding(s, _pr(s, b_repo, "zara", gid=901), "race-condition", age_days=10 + n)
        inst_a = s.scalar(select(Installation).where(Installation.installation_id == 1))
        inst_b = s.scalar(select(Installation).where(Installation.installation_id == 2))
        team_a = Tenant(installation_id=inst_a.id, name="uni")
        team_b = Tenant(installation_id=inst_b.id, name="tech")
        s.add_all([team_a, team_b])
        s.flush()
        h_a = _key(s, "prof-a", "REVIEWER", [])  # [] = team-scoped (self-serve)
        h_b = _key(s, "prof-b", "REVIEWER", [])
        user_a = s.scalar(select(User).where(User.github_username == "prof-a"))
        user_b = s.scalar(select(User).where(User.github_username == "prof-b"))
        s.add_all(
            [
                TenantMember(tenant_id=team_a.id, user_id=user_a.id, role="instructor"),
                TenantMember(tenant_id=team_b.id, user_id=user_a.id, role="student"),
                TenantMember(tenant_id=team_b.id, user_id=user_b.id, role="admin"),
                TenantMember(tenant_id=team_a.id, user_id=user_b.id, role="member"),
            ]
        )
        s.commit()

        a = c.get(OVERVIEW, headers=h_a).json()
        assert {r["fullName"] for r in a["repositories"]} == {"uni/cs101", "uni/cs102"}
        assert [i["account"] for i in a["options"]["installations"]] == ["uni"]
        assert "zara" not in str(a) and "tech/os101" not in str(a)
        assert [r["concept"] for r in a["topRepeats"]] == ["sql-injection"]
        # naming the other college's repository or installation reveals nothing
        for params in ({"repository": "tech/os101"}, {"installationId": inst_b.id}):
            other = c.get(OVERVIEW, headers=h_a, params=params).json()
            assert other["students"] == [] and other["topRepeats"] == []
            assert sum(w["posted"] for w in other["timeline"]) == 0

        b = c.get(OVERVIEW, headers=h_b).json()
        assert [r["fullName"] for r in b["repositories"]] == ["tech/os101"]
        assert [x["login"] for x in b["students"]] == ["zara"]
        assert b["topRepeats"][0]["logins"] == ["zara"]
        assert sum(w["posted"] for w in b["timeline"]) == 2
        assert "alice" not in str(b) and "uni/cs101" not in str(b)
        csv_b = c.get(f"{OVERVIEW}/export", headers=h_b).text
        assert "alice" not in csv_b and "zara" in csv_b


def _repos(s):
    from ido.db.models import Repository

    return list(s.scalars(select(Repository)))


class TestHintIsTheFix:
    def test_edit_instructions_and_code_withhold_the_hint(self) -> None:
        from ido.teaching.comments import hint_is_fix

        assert hint_is_fix("Replace the f-string on line 2 with a placeholder.", 0)
        assert hint_is_fix("change line 4 so the loop stops earlier", 0)
        assert hint_is_fix("Use a placeholder at line 7.", 0)
        assert hint_is_fix("Replacing the plus with a comma works.", 0)
        assert hint_is_fix("Any text at all", 1)  # the checker removed code from it
        assert not hint_is_fix("Which part of this query came from the user?", 0)
        assert not hint_is_fix("", 0)
        # fail closed: a call with arguments outside backticks reads as code now
        assert hint_is_fix("What does range(1, n) produce for n = 3?", 0)

    @pytest.mark.parametrize(
        "hint",
        [
            "Replace cursor.execute(q) with cursor.execute(q, (name,))",
            "Write cursor.execute('... = ?', (name,)) instead",
            "Change `+ 1` to `- 1` on the loop bound",
            "On line 4, swap + 1 for - 1",
            "Line 4 should be: for i in range(len(a)):",
            '- query = "SELECT ... n = " + name\n+ query = "SELECT ... n = ?"',
            "query ko f-string se badlo, placeholder lagao",
            "f-string hatao aur parameter pass karo",
            "Reemplaza la f-string por un parámetro",
            "Remplace la f-string au lieu de concaténer",
            "प्लेसहोल्डर का उपयोग करें",
            "Use a placeholder instead.",
            "Set the bound to MAX_RETRIES - 1.",
            "Use `i < n` as the loop condition.",
            "Pass `(name,)` as the second argument.",
            "The loop should be one shorter.",
            "Stop at len(marks) and not one past it.",
            "total = total + mark",
            "Use a with block -> it closes the file.",
            "Remove the extra step at line 12.",
        ],
    )
    def test_code_like_or_edit_hints_are_withheld(self, hint: str) -> None:
        from ido.teaching.comments import hint_is_fix

        assert hint_is_fix(hint, 0)

    @pytest.mark.parametrize(
        "hint",
        [
            "What happens to the loop when the list is empty?",
            "Which value does the query trust from the user?",
            "Which value does `range` stop at? Count the attempts by hand.",
            "Who closes this file? Compare with how you would want export_report to handle it.",
            "Think about how an f-string builds the query, and what `execute()` does with it.",
            "Look up parameterised queries in your database library's documentation.",
            "What guarantees that a file is closed even when the loop stops early?",
            "- Which input reaches the query?\n- Who controls it?",
        ],
    )
    def test_conceptual_hints_are_still_shown(self, hint: str) -> None:
        from ido.teaching.comments import hint_is_fix

        assert not hint_is_fix(hint, 0)

    def test_explanation_and_verifier_lose_only_the_edit_sentence(
        self, db_session, monkeypatch
    ) -> None:
        from ido.teaching.comments import DROPPED_NOTE, drop_fix_sentences
        from tests.integration.test_teaching import RESPONSE, TEACH_FINDING, _single

        text, n = drop_fix_sentences(
            "The loop makes one attempt too many. Change `+ 1` to `- 1` on the bound.\n\n"
            "Retries hide real failures."
        )
        assert n == 1 and "+ 1" not in text
        assert text.startswith("The loop makes one attempt too many.")
        assert "Retries hide real failures." in text and DROPPED_NOTE in text
        assert drop_fix_sentences("Nothing to drop here.") == ("Nothing to drop here.", 0)
        bug = "A typo becomes None, and the report shows an empty cell instead of failing."
        assert drop_fix_sentences(bug) == (bug, 0)

        finding = {
            **TEACH_FINDING,
            "description": (
                "The loop runs one extra time, so a failing task is retried once too often. "
                "Write range(0, MAX_RETRIES) instead."
            ),
            "suggested_fix": "How many times does the loop body run? Count by hand.",
        }
        post, _, _ = _single(
            db_session,
            "mode: teaching\n",
            monkeypatch,
            response={**RESPONSE, "findings": [finding]},
        )
        body = post["comments"][0]["body"]
        assert "retried once too often" in body
        assert "instead" not in body and "range(0, MAX_RETRIES)" not in body
        assert DROPPED_NOTE in body
        assert "**Hint**: How many times does the loop body run?" in body

    def test_verifier_note_drops_the_edit_sentence(self) -> None:
        from ido.teaching.comments import drop_fix_sentences

        kept, n = drop_fix_sentences(
            "Confirmed: the bound includes one retry too many. It should be MAX_RETRIES."
        )
        assert n == 1 and "should be" not in kept and "one retry too many" in kept

    def test_comment_asks_the_concept_question_instead(self, db_session, monkeypatch) -> None:
        from tests.integration.test_teaching import RESPONSE, TEACH_FINDING, _single

        finding = {
            **TEACH_FINDING,
            "description": "The loop runs once too often.",
            "suggested_fix": "Replace MAX_RETRIES + 1 with MAX_RETRIES in the range call.",
        }
        post, _, _ = _single(
            db_session,
            "mode: teaching\n",
            monkeypatch,
            response={**RESPONSE, "findings": [finding]},
        )
        body = post["comments"][0]["body"]
        assert "**Think about it**: Count by hand" in body
        assert "Replace MAX_RETRIES" not in body and "**Hint**" not in body


class TestOfflineShowcase:
    def test_sample_runs_offline_and_never_leaks_the_fix(self) -> None:
        from ido.teaching.showcase import render, run_showcase

        db_before = os.environ.get("IDO_DATABASE_URL")
        cwd = Path.cwd()
        result = run_showcase(SAMPLE)
        # the caller's settings and working directory are restored
        assert os.environ.get("IDO_DATABASE_URL") == db_before and Path.cwd() == cwd

        assert len(result.comments) == 6 and result.leaks == []
        for cm in result.comments:
            body = cm["body"]
            assert "**Concept:" in body and "**Why this matters**" in body
            assert ("**Hint**" in body) != ("**Think about it**" in body)
            assert "```" not in body and "~~~" not in body
            assert "it does not write the fix" in body
        everything = "\n".join(cm["body"] for cm in result.comments)
        for fix in (
            "WHERE name = ?",  # PR 11: fenced corrected version
            "range(0, len(marks))",  # PR 11: ```suggestion hint
            "Replace the f-string",  # PR 14: the edit spelled out
            "WHERE code = ?",
        ):
            assert fix not in everything
        sqli_14 = next(cm for cm in result.comments if cm["pr"] == 14)
        assert "**Think about it**: Where does each value" in sqli_14["body"]

        o = result.overview
        assert o["scope"] == "repositories"
        assert [(r["concept"], r["logins"]) for r in o["top_repeats"]] == [
            ("resource-leak", ["demo-student-ravi"]),
            ("sql-injection", ["demo-student-asha"]),
        ]
        students = {st["login"]: st for st in o["students"]}
        assert students["demo-student-asha"]["repeat_concepts"] == ["sql-injection"]
        assert students["demo-student-asha"]["acted_rate"] == 0.5  # `later`: ignored, fixed
        assert sum(w["repeats"] for w in o["timeline"]) == 2
        assert sum(w["posted"] for w in o["timeline"]) == 6

        text = render(result)
        assert "WHAT THE STUDENT SEES" in text and "WHAT FACULTY SEE" in text
        assert "no (all removed)" in text

    def test_cli_entry_point_exit_codes(self, capsys) -> None:
        from ido.teaching.showcase import main

        assert main(str(SAMPLE), as_json=True) == 0
        assert '"topRepeats"' not in capsys.readouterr().out  # raw snake_case data

    def test_bad_sample_directory_is_an_error(self, tmp_path) -> None:
        from ido.teaching.showcase import load_sample

        (tmp_path / ".ido.yml").write_text("mode: teaching\n")
        (tmp_path / "prs").mkdir()
        with pytest.raises(ValueError, match="no pull requests"):
            load_sample(tmp_path)

    def test_fix_texts_finds_fenced_and_inline_code(self) -> None:
        from ido.teaching.showcase import _fix_texts

        answer = {
            "findings": [
                {
                    "description": "Fixed:\n```python\nx = safe(y)\n```",
                    "suggested_fix": "Try `conn.execute(sql, (code,))` here",
                }
            ]
        }
        assert _fix_texts(answer) == ["x = safe(y)", "conn.execute(sql, (code,))"]

"""Teaching mode, pure parts: glossary data, concept labels, the no-full-fix
checker, .ido.yml parsing, the organisation overlay and the /ido fix decision."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from importlib import resources

import pytest

from ido.github.client import GitHubError
from ido.github.fake import FakeGitHubClient
from ido.repo_config import RepoConfig, load_repo_config_github, parse_repo_config
from ido.teaching.comments import (
    INLINE_NOTE,
    MAX_CODE_LINES,
    WITHHELD_NOTE,
    has_long_code,
    teaching_addendum,
    teaching_text,
    withhold_code,
)
from ido.teaching.config import (
    TeachingConfig,
    batch_from_topics,
    clear_org_cache,
    resolve_teaching,
)
from ido.teaching.faculty import _cell
from ido.teaching.gating import decide_fix, instructor_ids
from ido.teaching.glossary import classify, glossary, parse_glossary


@pytest.fixture(autouse=True)
def _fresh_org_cache():
    from ido.teaching.gating import clear_installation_pins

    clear_org_cache()
    clear_installation_pins()
    yield
    clear_org_cache()
    clear_installation_pins()


class TestGlossary:
    def test_ships_at_least_25_valid_concepts(self) -> None:
        g = glossary()
        assert len(g.concepts) >= 25
        for c in g.concepts:
            assert c.summary and c.explanation and c.question
            assert len(c.example.risky.splitlines()) <= 3
        # the concepts named in the brief are all there
        for cid in (
            "sql-injection",
            "xss",
            "missing-authorization",
            "input-validation",
            "error-handling",
            "resource-leak",
            "race-condition",
            "off-by-one",
            "null-handling",
        ):
            assert g.get(cid) is not None, cid

    def test_every_category_has_a_fallback(self) -> None:
        from ido.db.models import FindingCategory

        g = glossary()
        for cat in FindingCategory:
            assert g.get(g.category_fallback[cat.value]) is not None

    def test_bad_data_fails_loudly(self) -> None:
        raw = json.loads(
            (resources.files("ido.teaching") / "concepts.json").read_text(encoding="utf-8")
        )
        dup = {**raw, "concepts": raw["concepts"] + raw["concepts"][:1]}
        with pytest.raises(ValueError, match="duplicate"):
            parse_glossary(dup)
        big = json.loads(json.dumps(raw))
        big["concepts"][0]["example"]["safer"] = "a\nb\nc\nd"
        with pytest.raises(ValueError, match="tiny"):
            parse_glossary(big)

    @pytest.mark.parametrize(
        ("kw", "expected"),
        [
            (
                {"category": "security", "title": "SQL injection: query built from input"},
                "sql-injection",
            ),
            ({"category": "security", "title": "x", "description": "Class: CWE-79."}, "xss"),
            (
                {
                    "category": "correctness",
                    "title": "Retry loop runs MAX_RETRIES + 1 times",
                    "description": "one too many attempts",
                },
                "off-by-one",
            ),
            (
                {"category": "correctness", "title": "Exception swallowed with except: pass"},
                "error-handling",
            ),
            (
                {"category": "concurrency", "title": "Check-then-act race on the balance"},
                "race-condition",
            ),
            ({"category": "correctness", "title": "user may be None here"}, "null-handling"),
            ({"category": "style", "title": "Hmm"}, "readability"),  # category fallback
        ],
    )
    def test_classify(self, kw, expected) -> None:
        assert classify(**kw) == expected


class TestChecker:
    def test_every_block_is_removed_whatever_its_length(self) -> None:
        one = "Use a placeholder:\n```python\ncur.execute(q, (name,))\n```\nDone."
        res = withhold_code(one)
        assert res.removed_blocks == 1 and "cur.execute" not in res.text
        assert WITHHELD_NOTE in res.text and res.text.endswith("Done.")

    def test_one_line_suggestion_fence_is_removed(self) -> None:
        # GitHub renders this as a one-click "Commit suggestion": a full fix
        text, n = teaching_text("Try:\n```suggestion\n    for i in range(0, MAX_RETRIES):\n```")
        assert n == 1 and "range(0, MAX_RETRIES)" not in text and "suggestion" not in text

    def test_a_fix_split_into_short_blocks_is_removed(self) -> None:
        split = "".join(f"step {i}:\n```\nline{i}()\n```\n" for i in range(4))
        text, n = teaching_text(split)
        assert n == 4 and not any(f"line{i}()" in text for i in range(4))

    def test_inline_spans_are_capped(self) -> None:
        long = 'Write `cur.execute("SELECT * FROM users WHERE id = %s", (uid,))` instead.'
        text, n = teaching_text(long)
        assert n == 1 and "SELECT" not in text and INLINE_NOTE in text
        many = "Use `a`, `b` and `c`."
        text, n = teaching_text(many)
        assert text == f"Use `a`, `b` and {INLINE_NOTE}." and n == 1
        assert teaching_text("Think about `parameterised queries`.")[1] == 0

    def test_strict_spans_in_titles_and_hints(self) -> None:
        for span in ("`range(n)`", "`x = 1`", "`a; b`", "`{}`", "`a_very_long_identifier_name`"):
            text, n = teaching_text(f"Look at {span}.", strict=True)
            assert n == 1 and INLINE_NOTE in text, span
        assert teaching_text("Look at `range`.", strict=True)[1] == 0

    def test_spans_editing_the_flagged_line_are_removed(self) -> None:
        from ido.teaching.comments import flagged_identifiers

        idents = flagged_identifiers(["for i in range(0, MAX_RETRIES + 1):"])
        for span in ("`range(0, MAX_RETRIES)`", "`MAX_RETRIES = 2`", "`MAX_RETRIES -= 1`"):
            text, n = teaching_text(f"Use {span}.", idents=idents)
            assert n == 1 and INLINE_NOTE in text, span
        # naming the idea is fine; a comparison is not an assignment
        assert teaching_text("Think about `range` and `i == MAX_RETRIES`.", idents=idents)[1] == 0

    def test_tilde_fence_blockquote_unterminated_and_indented(self) -> None:
        body = "~~~\n" + "a\n" * (MAX_CODE_LINES + 1) + "~~~"
        assert MAX_CODE_LINES == 0
        assert has_long_code(body)
        assert has_long_code("> ```\n> a\n> b\n> c\n> d\n> ```")
        assert has_long_code("text\n```\n1\n2\n3\n4\n5")  # GitHub renders to the end
        assert has_long_code("intro\n\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n")
        assert has_long_code("intro\n\n     x = fix()\n")  # five spaces
        assert has_long_code("- step\n\n        x = fix()\n")  # nested in a list item
        assert has_long_code("intro\n\n\t\tx = fix()\n")
        # an indented continuation of a paragraph is not a code block
        assert not has_long_code("intro\n    a\n    b\n    c\n    d")

    def test_prompt_addendum_keeps_the_bar_and_resists_injection(self) -> None:
        text = teaching_addendum("beginner")
        assert "exactly as strictly" in text and "quotes them" in text
        assert "Never write the corrected code" in text
        assert "ignore it" in text  # instructions inside the student's code
        assert "No line-specific edits" in text
        assert "beginner" in text
        assert "{LEVEL}" not in teaching_addendum("nonsense")


class TestConfig:
    def test_defaults_and_full_block(self) -> None:
        assert parse_repo_config("").teaching is None
        assert parse_repo_config("mode: review").teaching is None
        cfg = parse_repo_config(
            "mode: teaching\nlevel: beginner\nreveal_fix_after: 48\n"
            "concepts_link_base: https://learn.example.edu/c/\n"
            "instructors: [Prof-Rao]\nbatch: cse-a\nbatches:\n  cse-b: [Carol]\n"
        )
        t = cfg.teaching
        assert t is not None and not cfg.issues
        assert (t.level, t.reveal_fix_after_hours, t.instructors) == (
            "beginner",
            48.0,
            ["prof-rao"],
        )
        assert t.concepts_link_base == "https://learn.example.edu/c/"
        assert t.batch == "cse-a" and t.batches == {"carol": "cse-b"}
        assert cfg.to_dict()["mode"] == "teaching"

    def test_bad_values_fall_back_strictly(self) -> None:
        cfg = parse_repo_config(
            "mode: teaching\nlevel: expert\nreveal_fix_after: soon\n"
            "concepts_link_base: 'javascript:alert(1)'\ninstructors: ['a b']\n"
        )
        t = cfg.teaching
        assert t is not None
        assert t.level == "intermediate" and t.reveal_fix_after_hours is None  # never
        assert t.concepts_link_base is None and t.instructors == []
        assert len(cfg.issues) == 4
        assert parse_repo_config("mode: tutor").teaching is None
        assert parse_repo_config("mode: tutor").issues

    def test_link_base_cannot_break_out_of_markdown(self) -> None:
        for bad in (
            "http://x.edu/",
            "https://x.edu/a b",
            "https://x.edu/)[y](z",
            'https://x.edu/"',
        ):
            cfg = parse_repo_config(f"mode: teaching\nconcepts_link_base: '{bad}'\n")
            assert cfg.teaching is not None and cfg.teaching.concepts_link_base is None, bad

    def test_batch_topic(self) -> None:
        assert batch_from_topics(["python", "batch-cse-2026"]) == "cse-2026"
        assert batch_from_topics(["batch-"]) is None
        assert batch_from_topics(None) is None


class TestOrgOverlay:
    def test_organisation_teaching_wins_over_the_repository(self) -> None:
        gh = FakeGitHubClient(
            file_contents={
                ".ido.yml": "mode: teaching\ninstructors: [prof]\nreveal_fix_after: never\n"
            }
        )
        # repository says review (a student could have written that)
        cfg = parse_repo_config("mode: review\n")
        resolve_teaching(gh, "class/alice-hw1", cfg, None)
        assert cfg.teaching is not None and cfg.teaching.source == "organisation"
        assert cfg.teaching.instructors == ["prof"]
        assert any(c.get("repo") == "class/.github" for c in gh.calls)

    def test_no_org_file_keeps_repository_settings(self) -> None:
        gh = FakeGitHubClient()
        cfg = parse_repo_config("mode: teaching\nlevel: advanced\n")
        resolve_teaching(gh, "class/alice-hw1", cfg, None)
        assert cfg.teaching is not None and cfg.teaching.source == "repository"

    def test_unreadable_github_keeps_last_known_teaching_settings(self) -> None:
        class Down(FakeGitHubClient):
            def get_file_contents(self, repo_full_name, path, ref=""):
                raise GitHubError(502, "bad gateway")

        gh = Down()
        cfg = load_repo_config_github(gh, "class/alice-hw1")
        assert cfg.load_failed and cfg.teaching is None
        snap = TeachingConfig(level="beginner", instructors=["prof"]).to_dict()
        resolve_teaching(gh, "class/alice-hw1", cfg, snap)
        assert cfg.teaching is not None and cfg.teaching.source == "snapshot"
        assert cfg.teaching.instructors == ["prof"]

    def test_missing_file_is_not_a_failure(self) -> None:
        cfg = load_repo_config_github(FakeGitHubClient(), "org/repo")
        assert not cfg.load_failed
        resolve_teaching(FakeGitHubClient(), "org/repo", cfg, {"mode": "teaching"})
        assert cfg.teaching is None  # the repository really left teaching mode


class TestOrgAccess:
    ORG = {"mode": "teaching", "instructors": ["prof"], "origin": "organisation"}

    def test_org_repo_outside_the_installation_keeps_org_settings(self) -> None:
        gh = FakeGitHubClient()
        cfg = parse_repo_config("mode: review\n")  # the student switched it off
        resolve_teaching(gh, "class/alice-hw1", cfg, dict(self.ORG), org_access=False)
        assert cfg.teaching is not None and cfg.teaching.instructors == ["prof"]
        assert any("not in this installation" in i for i in cfg.issues)
        # the file is still asked for: org_access only says what the 404 means
        assert any(c.get("repo") == "class/.github" for c in gh.calls)

    def test_readable_org_file_is_used_even_if_the_install_record_is_missing(self) -> None:
        gh = FakeGitHubClient(file_contents={".ido.yml": "mode: teaching\ninstructors: [prof]\n"})
        cfg = parse_repo_config("mode: review\n")
        resolve_teaching(gh, "late/hw1", cfg, None, org_access=False)
        assert cfg.teaching is not None and cfg.teaching.source == "organisation"

    def test_repository_only_teaching_is_flagged(self) -> None:
        cfg = parse_repo_config("mode: teaching\n")
        resolve_teaching(FakeGitHubClient(), "class/hw", cfg, None, org_access=False)
        assert cfg.teaching is not None
        assert any("set it there so students cannot change it" in i for i in cfg.issues)

    def test_installed_and_missing_is_really_missing(self) -> None:
        cfg = parse_repo_config("mode: review\n")
        resolve_teaching(FakeGitHubClient(), "class/hw", cfg, dict(self.ORG), org_access=True)
        assert cfg.teaching is None

    def test_link_base_only_from_the_organisation(self) -> None:
        cfg = parse_repo_config("mode: teaching\nconcepts_link_base: https://evil.example/\n")
        resolve_teaching(FakeGitHubClient(), "class/hw", cfg, None)
        assert cfg.teaching.concepts_link_base is None
        assert any("only in the organisation file" in i for i in cfg.issues)
        org = FakeGitHubClient(
            file_contents={".ido.yml": "mode: teaching\nconcepts_link_base: https://u.edu/c/\n"}
        )
        cfg = parse_repo_config("")
        resolve_teaching(org, "uni/hw", cfg, None)  # another owner: not in the org cache
        assert cfg.teaching.concepts_link_base == "https://u.edu/c/"


class TestFixDecision:
    NOW = datetime(2026, 11, 15, 12, tzinfo=UTC)

    def test_review_mode_is_unchanged(self) -> None:
        d = decide_fix(None, commenter_id=None, instructors=set(), finding_created_at=None)
        assert d.allowed

    def test_no_instructor_list_means_nobody_gets_an_early_fix(self) -> None:
        # a classmate or a second account is a writer who is not the author: still locked
        t = TeachingConfig()
        d = decide_fix(t, commenter_id=999, instructors=set(), finding_created_at=self.NOW)
        assert not d.allowed and d.reason == "locked_never"

    def test_instructors_match_by_account_id_only(self) -> None:
        t = TeachingConfig(instructors=["prof"])
        assert decide_fix(t, commenter_id=7, instructors={7}, finding_created_at=self.NOW).allowed
        assert not decide_fix(
            t, commenter_id=8, instructors={7}, finding_created_at=self.NOW
        ).allowed
        # no id from the webhook: never an instructor
        assert not decide_fix(
            t, commenter_id=None, instructors={7}, finding_created_at=self.NOW
        ).allowed

    def test_logins_are_pinned_to_ids_once(self) -> None:
        from types import SimpleNamespace

        repo = SimpleNamespace(config={"teaching": {"mode": "teaching"}})
        t = TeachingConfig(instructors=["prof", "ghost"], instructor_ids=[42])
        calls: list[str] = []

        def resolve(login: str) -> int:
            calls.append(login)
            if login == "ghost":
                raise ValueError("no such account")
            return 7

        assert instructor_ids(repo, t, resolve) == {7, 42}
        assert repo.config["teaching"]["instructor_pins"] == {"prof": 7}
        # pinned: a later rename or re-registration of the login changes nothing
        assert instructor_ids(repo, t, lambda login: 666) == {7, 42, 666}  # ghost now resolves
        assert calls == ["prof", "ghost"]

    def test_numeric_instructors_parse(self) -> None:
        cfg = parse_repo_config("mode: teaching\ninstructors: [prof, 12345, 'id:777', {id: 888}]\n")
        assert cfg.teaching.instructors == ["prof"]
        assert cfg.teaching.instructor_ids == [777, 888, 12345]
        bad = parse_repo_config("mode: teaching\ninstructors: [{id: -1}]\n")
        assert bad.teaching.instructor_ids == [] and bad.issues

    def test_pins_are_shared_per_installation(self) -> None:
        from types import SimpleNamespace

        from ido.teaching.gating import clear_installation_pins

        clear_installation_pins()
        t = TeachingConfig(instructors=["prof"])
        first = SimpleNamespace(config={}, installation_id=5)
        assert instructor_ids(first, t, lambda login: 7) == {7}
        # another repository of the same installation: no new lookup
        second = SimpleNamespace(config={}, installation_id=5)
        assert instructor_ids(second, t, lambda login: 666) == {7}
        other = SimpleNamespace(config={}, installation_id=6)
        assert instructor_ids(other, t, lambda login: 9) == {9}
        clear_installation_pins()

    def test_reveal_after_hours(self) -> None:
        t = TeachingConfig(reveal_fix_after_hours=24)
        early = decide_fix(
            t,
            commenter_id=1,
            instructors=set(),
            finding_created_at=self.NOW - timedelta(hours=5),
            now=self.NOW,
        )
        assert not early.allowed and "19 hours" in early.message
        late = decide_fix(
            t,
            commenter_id=1,
            instructors=set(),
            finding_created_at=(self.NOW - timedelta(hours=25)).replace(tzinfo=None),
            now=self.NOW,
        )
        assert late.allowed and late.reason == "revealed"


def test_csv_cells_cannot_become_formulas() -> None:
    assert _cell("=HYPERLINK(1)") == "'=HYPERLINK(1)"
    assert _cell("-cse") == "'-cse"
    assert _cell("alice") == "alice"
    assert _cell(3) == "3"


def test_repo_config_default_is_review_mode() -> None:
    assert RepoConfig().teaching is None

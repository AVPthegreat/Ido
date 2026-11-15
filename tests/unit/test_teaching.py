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
    MAX_CODE_LINES,
    WITHHELD_NOTE,
    has_long_code,
    teaching_addendum,
    withhold_code,
)
from ido.teaching.config import (
    TeachingConfig,
    batch_from_topics,
    clear_org_cache,
    resolve_teaching,
)
from ido.teaching.faculty import _cell
from ido.teaching.gating import decide_fix
from ido.teaching.glossary import classify, glossary, parse_glossary


@pytest.fixture(autouse=True)
def _fresh_org_cache():
    clear_org_cache()
    yield
    clear_org_cache()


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
    def test_short_snippet_kept_long_block_removed(self) -> None:
        short = "Use a placeholder:\n```python\ncur.execute(q, (name,))\n```\nDone."
        assert withhold_code(short).text == short
        long = "Fix:\n```python\n" + "\n".join(f"line{i} = {i}" for i in range(6)) + "\n```\nok"
        res = withhold_code(long)
        assert res.removed_blocks == 1 and "line3" not in res.text
        assert WITHHELD_NOTE in res.text and res.text.endswith("ok")

    def test_tilde_fence_blockquote_unterminated_and_indented(self) -> None:
        body = "~~~\n" + "a\n" * (MAX_CODE_LINES + 1) + "~~~"
        assert has_long_code(body)
        assert has_long_code("> ```\n> a\n> b\n> c\n> d\n> ```")
        assert has_long_code("text\n```\n1\n2\n3\n4\n5")  # GitHub renders to the end
        assert has_long_code("intro\n\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n")
        # an indented continuation of a paragraph is not a code block
        assert not has_long_code("intro\n    a\n    b\n    c\n    d")

    def test_inline_code_is_allowed(self) -> None:
        text = "Think about `parameterised queries`."
        assert withhold_code(text).text == text

    def test_prompt_addendum_keeps_the_bar_and_resists_injection(self) -> None:
        text = teaching_addendum("beginner")
        assert "exactly as strictly" in text and "quotes them" in text
        assert "Never write the corrected code" in text
        assert "ignore it" in text  # instructions inside the student's code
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


class TestFixDecision:
    NOW = datetime(2026, 11, 15, 12, tzinfo=UTC)

    def _t(self, **kw) -> TeachingConfig:
        return TeachingConfig(**kw)

    def test_review_mode_is_unchanged(self) -> None:
        assert decide_fix(None, commenter="a", pr_author="a", finding_created_at=None).allowed

    def test_author_is_never_the_instructor_by_default(self) -> None:
        t = self._t()
        d = decide_fix(t, commenter="Alice", pr_author="alice", finding_created_at=self.NOW)
        assert not d.allowed and d.reason == "locked_never"
        assert decide_fix(
            t, commenter="prof", pr_author="alice", finding_created_at=self.NOW
        ).allowed

    def test_instructor_list_is_exclusive(self) -> None:
        t = self._t(instructors=["prof"])
        assert not decide_fix(
            t, commenter="ta", pr_author="alice", finding_created_at=self.NOW
        ).allowed
        assert decide_fix(
            t, commenter="PROF", pr_author="alice", finding_created_at=self.NOW
        ).allowed

    def test_reveal_after_hours(self) -> None:
        t = self._t(reveal_fix_after_hours=24)
        early = decide_fix(
            t,
            commenter="alice",
            pr_author="alice",
            finding_created_at=self.NOW - timedelta(hours=5),
            now=self.NOW,
        )
        assert not early.allowed and "19 hours" in early.message
        late = decide_fix(
            t,
            commenter="alice",
            pr_author="alice",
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

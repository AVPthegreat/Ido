"""Unit rules of verify/repeats.py and the summary's "still open" block."""

from __future__ import annotations

from ido.llm.schema import FindingDraft
from ido.review.poster import format_summary
from ido.verify.gate import GatedFinding
from ido.verify.learnings import fingerprint
from ido.verify.repeats import EarlierFinding, Repeat, _quotes, match_earlier, still_open_lines


def _g(title: str, line: int, *, path: str = "a.py", evidence=None, category="security"):
    draft = FindingDraft(
        file_path=path,
        line_start=line,
        line_end=line,
        category=category,
        severity="high",
        title=title,
        description="d",
        evidence=evidence or [],
        confidence=0.9,
    )
    return GatedFinding(draft=draft, external_key="F-NEW01", gate_status="passed")


def _e(title: str, line: int, *, path: str = "a.py", quotes=(), category="security"):
    return EarlierFinding(
        finding_id=1,
        external_key="F-OLD01",
        file_path=path,
        line_start=line,
        category=category,
        title=title,
        fingerprint=fingerprint(title),
        quotes=_quotes(list(quotes)),
    )


QUOTE = 'cursor.execute(f"SELECT * FROM users WHERE id={uid}")'


def test_same_title_near_line_matches() -> None:
    hit = match_earlier(
        _g("SQL injection in get_user query", 12), [_e("SQL injection in get_user query", 10)]
    )
    assert hit is not None and hit.how == "title"


def test_other_file_never_matches() -> None:
    earlier = [_e("SQL injection in get_user query", 10, path="b.py", quotes=[QUOTE])]
    assert (
        match_earlier(_g("SQL injection in get_user query", 10, evidence=[QUOTE]), earlier) is None
    )


def test_far_away_same_title_needs_evidence() -> None:
    earlier = [_e("SQL injection in get_user query", 10)]
    assert match_earlier(_g("SQL injection in get_user query", 80), earlier) is None


def test_reworded_claim_with_same_quote_matches() -> None:
    earlier = [_e("SQL injection in get_user query", 10, quotes=[QUOTE])]
    hit = match_earlier(_g("User id interpolated into SQL", 30, evidence=["  " + QUOTE]), earlier)
    assert hit is not None and hit.how == "evidence"


def test_short_quotes_and_other_category_do_not_match() -> None:
    earlier = [_e("Bad thing", 10, quotes=["}", QUOTE])]
    assert match_earlier(_g("Other words entirely", 12, evidence=["}"]), earlier) is None
    assert (
        match_earlier(
            _g("Other words entirely", 12, evidence=[QUOTE], category="performance"), earlier
        )
        is None
    )


def _summary(**kw) -> str:
    base = dict(
        postable=[],
        rejected_count=0,
        truncated=False,
        skipped=[],
        injection_flag=False,
        model_summary="",
        prompt_version="v3",
        model_id="m",
    )
    base.update(kw)
    return format_summary(**base)


def test_summary_without_repeats_unchanged() -> None:
    assert "No verified findings" in _summary()
    assert "Still open" not in _summary()


def test_summary_lists_still_open_once() -> None:
    e = _e("SQL injection in get_user query", 10)
    repeats = [Repeat("F-A", e, "title"), Repeat("F-B", e, "evidence")]
    text = _summary(still_open=still_open_lines(repeats))
    assert "No new findings on this commit." in text
    assert "Still open from earlier commits (1)" in text
    assert text.count("F-OLD01") == 1
    assert "a.py:10" in text


def test_summary_caps_the_list() -> None:
    lines = [(f"F-K{i:04d}", "a.py", i, "t") for i in range(13)]
    text = _summary(still_open=lines)
    assert "and 3 more" in text

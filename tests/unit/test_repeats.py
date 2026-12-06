"""Unit rules of verify/repeats.py and the summary's "still open" block.

When in doubt Ido posts: these tests pin the cases where a NEW bug looks like
an old one and must not be hidden."""

from __future__ import annotations

from ido.llm.schema import FindingDraft
from ido.review.poster import format_summary
from ido.verify.gate import GatedFinding
from ido.verify.learnings import fingerprint
from ido.verify.repeats import (
    EarlierFinding,
    Repeat,
    _quotes,
    match_all,
    match_earlier,
    still_open_lines,
)

Q_USER = 'cursor.execute(f"SELECT * FROM users WHERE id={uid}")'
Q_ORDER = 'cursor.execute(f"SELECT * FROM orders WHERE id={oid}")'


def _g(title, line, *, path="a.py", evidence=None, category="security", key="F-NEW01"):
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
    return GatedFinding(draft=draft, external_key=key, gate_status="passed")


def _e(title, line, *, path="a.py", quotes=(), category="security", key="F-OLD01", fid=1):
    return EarlierFinding(
        finding_id=fid,
        external_key=key,
        file_path=path,
        line_start=line,
        category=category,
        title=title,
        fingerprint=fingerprint(title),
        quotes=_quotes(list(quotes)),
    )


def test_same_claim_same_quote_nearby_matches() -> None:
    earlier = [_e("SQL injection in get_user query", 10, quotes=[Q_USER])]
    hit = match_earlier(_g("SQL injection in get_user query", 14, evidence=[Q_USER]), earlier)
    assert hit is not None and hit.how == "title+evidence"


def test_get_user_vs_get_order_is_a_new_bug() -> None:
    """Regression: a second injection in a sibling function must be posted."""
    earlier = [_e("SQL injection in get_user query", 10, quotes=[Q_USER])]
    new = _g("SQL injection in get_order query", 18, evidence=[Q_ORDER])
    assert match_earlier(new, earlier) is None
    # even with an identical generic quote, the different title keeps it apart
    generic = _e("SQL injection in get_user query", 10, quotes=["except Exception:", Q_USER])
    new2 = _g("SQL injection in get_order query", 12, evidence=["except Exception:"])
    assert match_earlier(new2, [generic]) is None


def test_title_alone_or_quote_alone_is_not_enough() -> None:
    earlier = [_e("SQL injection in get_user query", 10, quotes=[Q_USER])]
    assert match_earlier(_g("SQL injection in get_user query", 10), earlier) is None
    assert (
        match_earlier(_g("User id interpolated into SQL", 10, evidence=[Q_USER]), earlier) is None
    )


def test_other_file_category_or_far_away_never_matches() -> None:
    earlier = [_e("SQL injection in get_user query", 10, quotes=[Q_USER])]
    same = dict(evidence=[Q_USER])
    assert (
        match_earlier(_g("SQL injection in get_user query", 10, path="b.py", **same), earlier)
        is None
    )
    assert (
        match_earlier(
            _g("SQL injection in get_user query", 10, category="performance", **same), earlier
        )
        is None
    )
    assert match_earlier(_g("SQL injection in get_user query", 40, **same), earlier) is None


def test_many_candidates_one_earlier_only_the_closest_is_a_repeat() -> None:
    """Regression: one earlier finding must not absorb several new candidates."""
    earlier = [_e("SQL injection in get_user query", 10, quotes=[Q_USER])]
    far = _g("SQL injection in get_user query", 25, evidence=[Q_USER], key="F-FAR01")
    near = _g("SQL injection in get_user query", 11, evidence=[Q_USER], key="F-NEAR1")
    hits = match_all([far, near], earlier)
    assert [h.candidate_key for h in hits] == ["F-NEAR1"]


def test_two_earlier_two_candidates_pair_up() -> None:
    earlier = [
        _e("SQL injection in get_user query", 10, quotes=[Q_USER], key="F-OLDA1", fid=1),
        _e("SQL injection in get_user query", 30, quotes=[Q_USER], key="F-OLDB1", fid=2),
    ]
    a = _g("SQL injection in get_user query", 12, evidence=[Q_USER], key="F-NEWA1")
    b = _g("SQL injection in get_user query", 31, evidence=[Q_USER], key="F-NEWB1")
    pairs = {h.candidate_key: h.earlier.external_key for h in match_all([a, b], earlier)}
    assert pairs == {"F-NEWA1": "F-OLDA1", "F-NEWB1": "F-OLDB1"}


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
    assert "Ido found nothing worth your time" in _summary()
    assert "Still open" not in _summary()


def test_summary_lists_still_open_once() -> None:
    e = _e("SQL injection in get_user query", 10)
    repeats = [Repeat("F-A", e, "x"), Repeat("F-B", e, "x")]
    text = _summary(still_open=still_open_lines(repeats))
    assert "No new findings on this commit." in text
    assert "Still open from earlier commits (1)" in text
    assert text.count("F-OLD01") == 1
    assert "a.py:10" in text


def test_summary_caps_the_list() -> None:
    lines = [(f"F-K{i:04d}", "a.py", i, "t") for i in range(13)]
    assert "and 3 more" in _summary(still_open=lines)

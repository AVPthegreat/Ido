"""Render guard (src/ido/github/render_guard.py) and the v3 sanitizer behind it.

- the guard's own check: what it rejects and what it lets through;
- guard(): clean bodies unchanged, structured fallback, plain fallback, never raises, metric;
- every GitHub write that carries a body goes through the guard (both clients);
- the review #43 probes (p1 to p5) as regression tests;
- five normal comments render unchanged (code with @property, &buf, #123, www.);
- a fuzz over every posted field with tabs, control characters, "> " prefixes,
  multi-line HTML, link definitions, letters before "@" and entities. 300 seeds
  by default; IDO_GUARD_FUZZ_SEEDS=5000 for a long local run.
"""

from __future__ import annotations

import ast
import os
import random
import time
from pathlib import Path
from typing import Any

import pytest

from ido.github import render_guard
from ido.github.client import GitHubClient
from ido.github.fake import FakeGitHubClient
from ido.github.render_guard import (
    CLOSING_REF,
    PLAIN_NOTE,
    Guarded,
    check,
    fallback_counts,
    fence_untrusted,
    guard,
    guard_commit_message,
    guard_title,
    plain_fallback,
)
from ido.github.sanitize import code_spans, escape_table_pipes, one_line, sanitize_comment
from ido.review.poster import format_inline_comment, format_summary
from ido.teaching.comments import teaching_text, withhold_code
from tests.unit.test_sanitize_fence_hotfix import _TEACH, _finding, _live, _summary

CONCEPT = "https://ido.example/concepts/"
SRC = Path(__file__).resolve().parents[2] / "src" / "ido"


def _safe(body: str) -> list[str]:
    """Live content, by the test's own renderer walk and by the guard's check."""
    trusted = [CONCEPT + c for c in _concept_ids(body)]
    return _live(body) + [f"{v.kind}: {v.detail}" for v in check(body, trusted)]


def _concept_ids(body: str) -> list[str]:
    out = []
    start = body.find(CONCEPT)
    while start >= 0:
        end = body.find(")", start)
        out.append(body[start + len(CONCEPT) : end])
        start = body.find(CONCEPT, end)
    return out


def _fallbacks() -> int:
    return sum(fallback_counts().values())


# --- the check ------------------------------------------------------------------------


class TestCheck:
    @pytest.mark.parametrize(
        ("body", "kind"),
        [
            ("a <img src=x> b", "html"),
            ("<div>\nx\n</div>", "html"),
            ("a <!-- hidden --> b", "html"),
            ("<details open>\n<summary>x</summary>\n\ny\n\n</details>", "html"),
            ("<details>\n<summary>hi @victim</summary>\n\n</details>", "mention"),
            ("<details>\n<summary>&#64;victim</summary>\n\n</details>", "mention"),
            ("[x](https://evil.example)", "link"),
            ("![p](https://evil.example/p.png)", "image"),
            ("[x][1]\n\n[1]: //evil.example", "link"),
            ("![p][1]\n\n[1]: //evil.example/p.png", "image"),
            ("go https://evil.example now", "link"),
            ("go www.evil.example now", "url"),
            ("mail v@evil.example", "mention"),
            ("hi @victim", "mention"),
            ("hi café@victim", "mention"),
            ("&#64;victim", "mention"),
            ("see #12", "reference"),
            ("see owner/repo#12", "reference"),
            ("see GH-12", "reference"),
            ("&#35;12", "reference"),
            ("<https://evil.example>", "link"),
            ("| a | b |\n|---|---|\n| @victim | x |", "mention"),
            ("~~@victim~~", "mention"),
            # review #43 round 4 (probes p6, p8)
            ("see foo_www.evil.com now", "url"),
            ("see *www.evil.com* now", "url"),
            ("see ~www.evil.com~ now", "url"),
            ("see (www.evil.com) now", "url"),
            ("mail a@-evil.com now", "mention"),
            ("mail a@_evil.com now", "mention"),
            ("mail a@.evil.com now", "mention"),
            ("see [^1]\n\n[^1]: a b c\n\n    @victim and https://evil.com", "footnote"),
            ("note[^x] here", "footnote"),
        ],
    )
    def test_rejects(self, body: str, kind: str) -> None:
        assert kind in {v.kind for v in check(body)}, check(body)

    @pytest.mark.parametrize(
        "body",
        [
            "Use `@property` and `#123` and `www.example.com` and `<img>`.",
            "```\n<img src=x> @victim #12 https://evil.example\n```",
            "    indented @victim code\n",
            "<details>\n<summary>Verifier and details</summary>\n\nbody\n\n</details>",
            "see utils.py and a.io",
            "path //not.a.link here",
            "#\u200d12 and @\u200dvictim and GH\u200d-1",
            "## Ido review\n\n**1 high** — 1 verified finding(s) below.",
            "see \\[^1] escaped, and `[^1]` in code",
            "a @ b and a@ b and @@ -1,3 +1,4 @@",
        ],
    )
    def test_accepts(self, body: str) -> None:
        assert check(body) == []

    def test_trusted_link_only(self) -> None:
        url = "https://github.com/o/r/blob/abc/a.py#L1-L2"
        body = f"[a.py:1]({url})"
        assert check(body, [url]) == []
        assert {v.kind for v in check(body)} == {"link"}
        assert {v.kind for v in check(body, [url + "x"])} == {"link"}

    def test_size(self) -> None:
        assert {v.kind for v in check("a" * 70_000)} == {"size"}


# --- guard() -------------------------------------------------------------------------


class TestGuard:
    def test_clean_body_unchanged(self) -> None:
        before = _fallbacks()
        assert guard("plain `@x` text") == "plain `@x` text"
        assert _fallbacks() == before

    def test_structured_fallback_used(self) -> None:
        before = fallback_counts().get("test_where", 0)
        out = guard("hi @victim", fallback="safe ```x```", where="test_where")
        assert out == "safe ```x```"
        assert fallback_counts()["test_where"] == before + 1

    def test_callable_fallback(self) -> None:
        assert guard("<b>x</b>", fallback=lambda: "ok") == "ok"

    def test_bad_fallback_gives_plain(self) -> None:
        out = guard("hi @victim", fallback="also @victim")
        assert out.startswith(PLAIN_NOTE)
        assert check(out) == []

    def test_raising_fallback_gives_plain(self) -> None:
        def boom() -> str:
            raise RuntimeError("x")

        out = guard("hi @victim", fallback=boom)
        assert out.startswith(PLAIN_NOTE) and check(out) == []

    def test_check_failure_never_raises(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def broken(*_: Any, **__: Any) -> Any:
            raise ValueError("parser broke")

        monkeypatch.setattr(render_guard, "check", broken)
        out = guard("anything")
        assert out.startswith(PLAIN_NOTE) and "anything" in out

    def test_plain_fallback_is_safe_for_hostile_text(self) -> None:
        nasty = "````\n<img src=x> @victim\n`````\n#12 https://evil.example\x01\t```"
        out = plain_fallback(nasty)
        assert check(out) == [] and _live(out) == []

    def test_fence_longer_than_any_run(self) -> None:
        out = fence_untrusted("a ````` b\n```")
        assert out.startswith("``````\n") and out.endswith("\n``````")

    def test_guarded_carries_trusted_links_to_the_client_recheck(self) -> None:
        url = CONCEPT + "sql-injection"
        body = guard(f"[Learn more]({url})", [url])
        assert isinstance(body, Guarded) and body.trusted_links == {url}
        assert guard(body) == body  # the client re-check, with no links of its own

    def test_title(self) -> None:
        assert guard_title("Fix the parser") == "Fix the parser"
        out = guard_title("Fix #12 for @victim via https://evil.example GH-3")
        assert check(out) == []


def test_metric_lines() -> None:
    guard("<b>x</b>", where="metric_probe")
    lines = render_guard.metric_lines()
    assert "# TYPE ido_comment_guard_fallback_total counter" in lines
    assert any(
        ln.startswith('ido_comment_guard_fallback_total{where="metric_probe"}') for ln in lines
    )


# --- every GitHub write goes through the guard ----------------------------------------


class _Spy:
    def __init__(self) -> None:
        self.seen: list[tuple[str, str]] = []

    def guard(self, body: str, *_: Any, where: str = "", **__: Any) -> str:
        self.seen.append((where, str(body)))
        return f"GUARDED[{body}]"

    def title(self, title: str, *, where: str = "") -> str:
        self.seen.append((where, title))
        return f"TITLE[{title}]"


@pytest.mark.parametrize("module", ["ido.github.client", "ido.github.fake"])
def test_every_post_goes_through_the_guard(module: str, monkeypatch: pytest.MonkeyPatch) -> None:
    spy = _Spy()
    monkeypatch.setattr(f"{module}.guard", spy.guard)
    monkeypatch.setattr(f"{module}.guard_title", spy.title)
    sent: list[dict] = []
    if module == "ido.github.client":
        client: Any = GitHubClient(pat_token="t")

        def fake_request(_method: str, _path: str, *, json_body: Any = None, **__: Any) -> dict:
            sent.append(json_body)
            return {"id": 1, "number": 2}

        monkeypatch.setattr(client, "_request_json", fake_request)
    else:
        client = FakeGitHubClient()
    client.post_review("o/r", 1, body="S", comments=[{"path": "a", "line": 1, "body": "I"}])
    client.post_issue_comment("o/r", 1, "C")
    client.create_pull("o/r", title="T", head="h", base="b", body="P")
    assert spy.seen == [
        ("review_summary", "S"),
        ("inline_comment", "I"),
        ("issue_comment", "C"),
        ("pull_title", "T"),
        ("pull_body", "P"),
    ]
    if module == "ido.github.client":
        posted = sent
    else:
        posted = [{k: v for k, v in c.items() if k != "op"} for c in client.calls]
    assert posted[0]["body"] == "GUARDED[S]"
    assert posted[0]["comments"][0]["body"] == "GUARDED[I]"
    assert posted[1]["body"] == "GUARDED[C]"
    assert posted[2]["body"] == "GUARDED[P]" and posted[2]["title"] == "TITLE[T]"


# every GitHubClient method that writes text GitHub renders (integration of
# #43 with #40's check run; later demo-day branches add theirs here)
WRITERS = [
    "create_check_run",
    "create_commit",
    "create_pull",
    "merge_pull",  # #39 prodfix: the squash commit title
    "post_issue_comment",
    "post_review",
    "reply_to_review_comment",  # #38 proof
    "update_check_run",  # proof job: "Ido: N issues, M proven" (output only)
    "update_review",  # #38 proof: the summary's final count
    "update_review_comment",  # #38 proof: PROVEN / not proven edits
]


_HOSTILE_OUTPUT = {
    "title": "2 issues @victim #12",
    "summary": "<img src=x> @victim [x](https://evil.example)",
    "text": "see #12",
    "annotations": [{"path": "a.py", "title": "@victim", "message": "fixes #3\n@team https://e.x"}],
}


def _assert_check_output_safe(out: dict) -> None:
    assert check(out["summary"]) == [] and check(out["text"]) == []
    assert check(out["title"]) == []
    ann = out["annotations"][0]
    assert check(ann["title"]) == [] and check(ann["message"]) == []
    assert not CLOSING_REF.search(ann["message"])
    assert ann["path"] == "a.py"


def test_check_run_output_goes_through_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeGitHubClient()
    fake.create_check_run(
        "o/r", name="Ido", head_sha="s", conclusion="neutral", output=_HOSTILE_OUTPUT
    )
    _assert_check_output_safe(fake.calls[-1]["output"])

    sent: list[Any] = []

    def fake_request(_method: str, _path: str, *, json_body: Any = None, **__: Any) -> dict:
        sent.append(json_body)
        return {}

    real = GitHubClient(pat_token="t")
    monkeypatch.setattr(real, "_request_json", fake_request)
    real.create_check_run(
        "o/r", name="Ido", head_sha="s", conclusion="neutral", output=_HOSTILE_OUTPUT
    )
    _assert_check_output_safe(sent[0]["output"])


def test_check_run_update_goes_through_the_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = FakeGitHubClient()
    fake.create_check_run("o/r", name="Ido", head_sha="s", conclusion="failure", output={})
    fake.update_check_run("o/r", 77777777, output=_HOSTILE_OUTPUT)
    _assert_check_output_safe(fake.calls[-1]["output"])
    assert fake.check_runs_created[77777777]["conclusion"] == "failure"

    sent: list[Any] = []

    def fake_request(_method: str, _path: str, *, json_body: Any = None, **__: Any) -> dict:
        sent.append(json_body)
        return {}

    real = GitHubClient(pat_token="t")
    monkeypatch.setattr(real, "_request_json", fake_request)
    real.update_check_run("o/r", 5, output=_HOSTILE_OUTPUT)
    _assert_check_output_safe(sent[0]["output"])
    assert set(sent[0]) == {"output"}  # never a conclusion or status


def test_merge_commit_title_cannot_close_an_issue(monkeypatch: pytest.MonkeyPatch) -> None:
    title = "Ido prod fix: fixes #12 for @victim (closes owner/repo#3)"
    fake = FakeGitHubClient()
    fake.merge_pull("o/r", 5, sha="s", method="squash", title=title, message=title)
    sent: list[Any] = []

    def fake_request(_method: str, _path: str, *, json_body: Any = None, **__: Any) -> dict:
        sent.append(json_body)
        return {}

    real = GitHubClient(pat_token="t")
    monkeypatch.setattr(real, "_request_json", fake_request)
    real.merge_pull("o/r", 5, sha="s", method="squash", title=title, message=title)
    for out in (
        fake.calls[-1]["title"],
        fake.calls[-1]["message"],
        sent[0]["commit_title"],
        sent[0]["commit_message"],
    ):
        assert not CLOSING_REF.search(out) and check(out) == []
        assert out.startswith("Ido prod fix")


def test_no_other_write_carries_a_body() -> None:
    """A new client method that sends a "body" or "title" must call the guard too:
    every method of GitHubClient whose JSON has such a key calls guard/guard_title,
    and nothing outside the client posts comments itself."""
    src = (SRC / "github" / "client.py").read_text()
    tree = ast.parse(src)
    cls = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "GitHubClient")
    writers = []
    for fn in cls.body:
        if not isinstance(fn, ast.FunctionDef):
            continue
        keys = {
            k.value
            for node in ast.walk(fn)
            if isinstance(node, ast.Dict)
            for k in node.keys
            if isinstance(k, ast.Constant)
        }
        if keys & {"body", "title", "comments", "output", "message", "commit_title"}:
            writers.append(fn.name)
            calls = {
                n.func.id
                for n in ast.walk(fn)
                if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
            }
            guards = {
                "guard",
                "guard_title",
                "guard_commit_message",
                "guard_check_output",
                "_guarded_comments",
            }
            assert calls & guards, fn.name
    assert sorted(writers) == WRITERS
    for path in SRC.rglob("*.py"):
        if path.name in ("client.py", "fake.py") and path.parent.name == "github":
            continue
        text = path.read_text()
        assert "/comments" not in text or "issues/" not in text, path
        assert "/pulls/{" not in text or "reviews" not in text, path


# --- review #43 probes ----------------------------------------------------------------

P1_CASES = {
    "ctrl_mention": "hi @\x01victim",
    "ctrl_ref": "see #\x0112",
    "ctrl_html": "<\x01img src=https://evil.example/p.png>",
    "ctrl_url": "go h\x01ttps://evil.example/x",
    "multiline_img": 'text\n<img\nsrc="//evil.example/p.png">',
    "multiline_a": "text <a\nhref=//evil.example>click</a>",
    "refdef_link": "[click here][1]\n\n[1]: //evil.example/x",
    "refdef_img": "![p][1]\n\n[1]: //evil.example/p.png",
    "shortcut": "[evil]\n\n[evil]: //evil.example",
    "unicode_mention": "café@victim",
    "email": "mail victim@evil.example",
    "bidi": "\u202e@victim",
    "zero_width": "h\u200bttps://evil.example @\u200bvictim",
}


@pytest.mark.parametrize("name", sorted(P1_CASES))
def test_probe_p1_normalize_before_filters(name: str) -> None:
    text = P1_CASES[name]
    before = _fallbacks()
    assert _safe(sanitize_comment(text)) == []
    assert _safe(format_inline_comment(_finding(description=text))) == []
    assert _safe(format_inline_comment(_finding(description=text), _TEACH)) == []
    assert _safe(_summary(model_summary=text)) == []
    assert _fallbacks() == before  # fixed in the sanitizer, not only caught by the guard


P2_QUOTED = "```\n> ```\n<img src=//evil.example/p.png> @victim\n```"
P2_TAB = "```\n\t```\n<img src=//evil.example/p.png> @victim\n```"


@pytest.mark.parametrize("payload", [P2_QUOTED, P2_TAB])
@pytest.mark.parametrize("field", ["description", "suggested_fix", "justification", "evidence"])
def test_probe_p2_quote_depth_and_tabs(payload: str, field: str) -> None:
    kw: dict[str, Any] = {"evidence": [payload]} if field == "evidence" else {field: payload}
    before = _fallbacks()
    for teaching in (None, _TEACH):
        body = format_inline_comment(_finding(**kw), teaching)
        assert _safe(body) == [], body
    assert _fallbacks() == before


def test_probe_p2_withhold_code_reads_quote_depth() -> None:
    out = withhold_code(P2_QUOTED)
    assert out.removed_blocks == 1 and "<img" not in out.text and "@victim" not in out.text
    # a fence inside a quote ends where the quote ends
    quoted = "> ```\n> code\nlive text\n```"
    res = withhold_code(quoted)
    assert res.removed_blocks == 1 and "live text" in res.text


_REDOS_N = 100_000
_REDOS = {
    "backticks": "`" * _REDOS_N,
    "fence_lines": "```\n" * (_REDOS_N // 4),
    "open_then_lines": "```\n" + "x\n" * (_REDOS_N // 2),
    "tilde": "~~~ " + "`" * _REDOS_N,
    "spaces_bt": " " * _REDOS_N + "```",
    "amp": "&" * _REDOS_N,
    "ampnum": "&#" * (_REDOS_N // 2),
    "lt": "<a" * (_REDOS_N // 2),
    "comment": "<!--" * (_REDOS_N // 4),
    "imgbr": "![" * (_REDOS_N // 2),
    "link": "[" * _REDOS_N + "](" * 10,
    "linkbr": "[](" * (_REDOS_N // 3),
    "hash": "#1" * (_REDOS_N // 2),
    "gh": "GH-" * (_REDOS_N // 3),
    "at": "@" * _REDOS_N,
    "www": "www." * (_REDOS_N // 4),
    "pipes": "\\|" * (_REDOS_N // 2),
    "quote": "> " * (_REDOS_N // 2) + "```",
    "mixed_amp": ("&a" * 5000 + ";") * 10,
    "many_opens_teach": "```\n> ```\n" * (_REDOS_N // 10),
    "teach_span": "`a" * (_REDOS_N // 2),
    "ctrl": "\x01@" * (_REDOS_N // 2),
}
_REDOS_FNS = {
    "sanitize": lambda s: sanitize_comment(s, max_chars=4000),
    "one_line": lambda s: one_line(s, 200),
    "withhold": withhold_code,
    "pipes": escape_table_pipes,
    "teach": lambda s: teaching_text(s, max_chars=1500, strict=True),
    "spans": code_spans,
    "guard": guard,
}


@pytest.mark.parametrize("fn", sorted(_REDOS_FNS))
def test_probe_p3_p5_no_redos(fn: str) -> None:
    """100 KB of each pathological input: every function stays linear."""
    for name, text in _REDOS.items():
        start = time.perf_counter()
        _REDOS_FNS[fn](text)
        assert time.perf_counter() - start < 2.0, (fn, name)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Mark it `@property` or `@Override`.", "Mark it `@property` or `@Override`."),
        ("Use `&lt;` not `<`", "Use `&lt;` not `<`"),
        ("Set `p = &buf;` first", "Set `p = &buf;` first"),
        ("See `#123` and `GH-5`", "See `#123` and `GH-5`"),
        ("Use `www.example.com`", "Use `www.example.com`"),
        ("Fixed in PR #12", "Fixed in PR #\u200d12"),
        (
            "```suggestion\nx = 1  # see #12 @victim\n```",
            "```suggestion\nx = 1  # see #12 @victim\n```",
        ),
        ("A & B; x&y;", "A & B; x&amp;y;"),
    ],
)
def test_probe_p4_code_spans_untouched(text: str, expected: str) -> None:
    assert sanitize_comment(text) == expected


def test_sanitize_is_idempotent_on_its_output() -> None:
    for text in [*P1_CASES.values(), P2_QUOTED, "a | b [x](y) <b>c</b> `d|e` #1 @x & &#64;"]:
        once = sanitize_comment(text)
        assert sanitize_comment(once) == once, text


def test_truncation_inside_a_code_span_does_not_expose_it() -> None:
    text = "intro " + "`" + "@victim " * 40 + "`"
    out = sanitize_comment(text, max_chars=60)
    assert len(out) <= 60 and _safe(out) == []


# --- normal comments render unchanged ---------------------------------------------------

NORMAL = [
    "Mark the getter with `@property` so callers read it as an attribute.",
    "Initialise the pointer first: `p = &buf;` is missing, so `*p` reads garbage.",
    "This repeats the bug from `#123`; the guard in `check()` is skipped.",
    "The default host `www.example.com` is hard-coded; read it from settings.",
    "Use a parameterised query:\n\n```python\n"
    "cur.execute('SELECT * FROM t WHERE id = %s', (uid,))\n"
    "# see #12, @owner, https://example.com\n```",
]


@pytest.mark.parametrize("text", NORMAL)
def test_normal_comments_render_unchanged(text: str) -> None:
    before = _fallbacks()
    assert sanitize_comment(text) == text
    g = _finding(description=text, suggested_fix=text, evidence=["p = buf"], justification=text)
    body = format_inline_comment(g)
    if "```" not in text:  # description, verifier, suggested fix, verbatim
        assert body.count(text) == 3, body
    else:  # the fix's code goes in a layout fence longer than any run in the comment (#40)
        assert body.count(text) == 2, body
        assert body.count(text.splitlines()[-2]) == 3, body
    assert _safe(body) == []
    summary = _summary(model_summary=text)
    assert text in summary and _safe(summary) == []
    assert _fallbacks() == before


class TestRound4:
    """Review #43 round 4: sanitizer e-mail rule, commit messages, closing keywords."""

    @pytest.mark.parametrize("text", ["mail a@-evil.com", "a@_evil.com", "a@.evil.com"])
    def test_sanitizer_breaks_email_autolinks(self, text: str) -> None:
        out = sanitize_comment(text)
        assert check(out) == [], out

    def test_sanitizer_escapes_footnotes(self) -> None:
        out = sanitize_comment("see [^1]\n\n[^1]: a\n\n    @victim https://evil.com")
        assert check(out) == [], out

    def test_worker_reason_through_one_line(self) -> None:
        reason = "single_file: paths ['x_www.evil.com/login', 'a@-evil.com'] != ['app.py']"
        assert check(one_line(reason, 500)) == []

    @pytest.mark.parametrize(
        "text",
        [
            "Fixes #12",
            "closes owner/other#3",
            "RESOLVED: GH-4",
            "fix https://github.com/o/r/issues/5",
            "Resolves www.github.com/o/r/issues/5",
            "x\n\nFixed #1 and closes #2\nfixes: o/r#3",
        ],
    )
    def test_closing_keywords_never_survive_in_a_commit_message(self, text: str) -> None:
        assert CLOSING_REF.search(text) is not None
        out = guard_commit_message(text)
        assert CLOSING_REF.search(out) is None, out
        assert all(check(line) == [] for line in out.split("\n")), out
        assert out.count("\n") == text.count("\n")

    def test_commit_message_plain_text_unchanged(self) -> None:
        msg = "Ido fix for F-1: Off-by-one in retry\n\nRequested by alice (preview FX-1)."
        assert guard_commit_message(msg) == msg

    def test_closing_word_breaker_when_the_title_guard_misses(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(render_guard, "guard_title", lambda line, where="": line)
        out = guard_commit_message("Fixes #12; closes #3")
        assert CLOSING_REF.search(out) is None and "#12" in out


# --- fuzz -----------------------------------------------------------------------------

_FRAGMENTS = [
    # tabs
    "\t```",
    "\t- item",
    "> \t```",
    # control, bidi and zero-width characters
    "@\x01victim",
    "#\x0112",
    "<\x01img src=//evil.example/p.png>",
    "h\x01ttps://evil.example/x",
    "\u202e@victim",
    "@\u200bvictim",
    # blockquote prefixes
    "> ```",
    "> > ```",
    ">```",
    "> ~~~",
    ">",
    # multi-line HTML
    "<img",
    'src="//evil.example/p.png">',
    "<a",
    "href=//evil.example>click</a>",
    "<!--",
    "-->",
    "<details>",
    "<summary>@victim</summary>",
    # link and image definitions
    "[1]: //evil.example/x",
    "[evil]: https://evil.example",
    "![p][1]",
    "[click][1]",
    "[evil]",
    "[x](https://evil.example)",
    # letters before @
    "café@victim",
    "ñ@victim",
    "x@victim",
    "victim@evil.example",
    # entities
    "&#64;victim",
    "&#x40;victim",
    "&commat;victim",
    "&#35;12",
    "&lt;img src=x&gt;",
    "&#60;img src=x&#62;",
    "&amp;#64;victim",
    # code spans with payloads
    "`@property`",
    "`#123` and `www.example.com`",
    "``a ` b``",
    "\\`not code @victim`",
    # review #43 round 4
    "foo_www.evil.com",
    "*www.evil.com*",
    "(www.evil.com)",
    "a@-evil.com",
    "a@_evil.com",
    "[^1]",
    "[^1]: @victim",
    "    @victim https://evil.com",
    "Fixes #12",
    "closes owner/other#3",
]


def _fuzz_text(rng: random.Random) -> str:
    from tests.unit.test_sanitize_fence_hotfix import _HOSTILE, _PIECES

    pool = _PIECES + _HOSTILE + _FRAGMENTS
    parts = []
    for _ in range(rng.randint(1, 12)):
        piece = rng.choice(pool)
        parts.append(piece)
        parts.append(rng.choice(["\n", "\n", " ", "", "\n\n"]))
    return "".join(parts) or "x"


GUARD_FUZZ_SEEDS = int(os.environ.get("IDO_GUARD_FUZZ_SEEDS", "300"))


@pytest.mark.parametrize("seed", range(GUARD_FUZZ_SEEDS))
def test_fuzz_every_posted_field(seed: int) -> None:
    """Every untrusted field in review and teaching mode and in the summary:
    nothing renders live, and the sanitizer alone is enough (the guard never
    has to fall back)."""
    rng = random.Random(70_000 + seed)
    before = _fallbacks()
    text = _fuzz_text(rng)
    out = sanitize_comment(text)
    assert _safe(out) == [], (seed, text, out)
    title = (" ".join(_fuzz_text(rng).split()) + " xyz")[:120]
    g = _finding(
        title=title,
        description=_fuzz_text(rng),
        suggested_fix=_fuzz_text(rng),
        evidence=[_fuzz_text(rng) for _ in range(rng.randint(1, 4))],
        justification=_fuzz_text(rng),
    )
    for teaching in (None, _TEACH):
        body = format_inline_comment(g, teaching)
        assert _safe(body) == [], (seed, body)
    summary = _summary(
        model_summary=_fuzz_text(rng), still_open_title=_fuzz_text(rng), path=_fuzz_text(rng)
    )
    assert _safe(summary) == [], (seed, summary)
    assert _fallbacks() == before, (seed, fallback_counts())


def test_summary_fallback_keeps_layout() -> None:
    """If the guard ever rejects a summary, the fallback keeps Ido's layout and
    fences the model text (forced here by a check that rejects the first body)."""
    calls = {"n": 0}
    real = render_guard.check

    def first_fails(body: str, trusted: Any = ()) -> Any:
        calls["n"] += 1
        return (
            [render_guard.Violation("html", "forced")] if calls["n"] == 1 else real(body, trusted)
        )

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(render_guard, "check", first_fails)
        out = format_summary(
            postable=[_finding()],
            rejected_count=2,
            truncated=False,
            skipped=[("vendor/x.js", "vendored")],
            injection_flag=False,
            model_summary="Looks fine @victim",
            prompt_version="v",
            model_id="m",
        )
    assert out.startswith("### 🔍 Ido review") and "🟠 1 high" in out
    assert "```\nLooks fine @victim\n```" in out
    assert check(out) == []


def test_inline_fallback_keeps_layout(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = {"n": 0}
    real = render_guard.check

    def first_fails(body: str, trusted: Any = ()) -> Any:
        calls["n"] += 1
        return (
            [render_guard.Violation("html", "forced")] if calls["n"] == 1 else real(body, trusted)
        )

    monkeypatch.setattr(render_guard, "check", first_fails)
    out = format_inline_comment(_finding(description="Bad @victim", evidence=["q <b>"]))
    assert out.startswith("🟠 **High**")
    assert "```\nBad @victim\n```" in out and "```\nq <b>\n```" in out
    assert out.rstrip().endswith("verified by G0\n```")
    assert check(out) == []


def test_code_span_scanner_matches_commonmark() -> None:
    """code_spans() (sanitizer and teaching) pairs backticks exactly as markdown-it
    does, backslash escapes included, on 3000 random strings."""
    from markdown_it import MarkdownIt

    md = MarkdownIt("commonmark")

    def norm(x: str) -> str:
        x = x.replace("\n", " ")
        if len(x) > 2 and x[0] == " " and x[-1] == " " and x.strip(" "):
            x = x[1:-1]
        return x

    for seed in range(3000):
        rng = random.Random(seed)
        text = "x" + "".join(rng.choice("``\\a b") for _ in range(rng.randint(1, 14)))
        ours = []
        for s, e in code_spans(text):
            span = text[s:e]
            k = len(span) - len(span.lstrip("`"))
            ours.append(norm(span[k : len(span) - k]))
        theirs = [
            c.content
            for tok in md.parse(text)
            for c in tok.children or []
            if c.type == "code_inline"
        ]
        assert ours == theirs, (seed, text)

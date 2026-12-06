"""Render guard: the last check on every comment body before it is posted to GitHub.

The sanitizer rewrites untrusted text with string rules. Rules can disagree with
the renderer, and five rounds of fixes showed that they do. This module does
not rewrite anything: it parses the *final* body the way GitHub will
(CommonMark, plus linkify, tables and strikethrough) and looks at what would
actually render. Outside code, a body is rejected when it contains:

- raw HTML (``html_inline`` / ``html_block``), except the exact layout tags
  ``<details>``, ``</details>``, ``<summary>`` and ``</summary>``, with no attributes,
  and the proof marker ``<!-- ido-proof -->`` (PR #38);
- a link or an image whose target is not one the layout built (``trusted_links``);
- text with an ``@mention`` (or an e-mail address), a ``#N`` / ``owner/repo#N`` /
  ``GH-N`` reference, or a bare URL (``http://``, ``https://``, ``ftp://``, ``www.``,
  ``mailto:``, ``xmpp:``).

A rejected body is never raised and never skipped: ``guard`` returns a safe
fallback instead (the caller's own fallback with every untrusted field fenced,
or, failing that, the whole body inside one code block), counts it in
``ido_comment_guard_fallback_total`` and logs a warning.

API (shared with PR #40, which takes this file as is)::

    guard(body, trusted_links) -> body          # what the clients and formatters call
    guard_title / guard_commit_message / guard_check_output   # titles, commits, check runs
    check(body, trusted_links) -> [Violation]   # the pure check, for tests and the sanitizer
    fence_untrusted(text) -> str                # a code block nothing in ``text`` can close
"""

from __future__ import annotations

import html
import logging
import re
import threading
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from markdown_it import MarkdownIt
from markdown_it.token import Token

logger = logging.getLogger(__name__)

METRIC = "ido_comment_guard_fallback_total"
# the only HTML the layout itself writes (PR #40's collapsed blocks)
# and the proof marker #38's deferred proof job appends before its section (an
# HTML comment: renders nothing; the sanitizer removes every tag from model text)
LAYOUT_TAGS = frozenset(
    {"<details>", "</details>", "<summary>", "</summary>", "<!-- ido-proof -->"}
)
# GitHub refuses comment bodies above 65536 characters; the plain fallback stays under it
MAX_BODY_CHARS = 65_000
PLAIN_NOTE = (
    "*Ido could not confirm that this comment renders safely, so it is shown as plain text.*"
)

# --- the parser ----------------------------------------------------------------

_local = threading.local()


def _parser() -> MarkdownIt:
    """One parser per thread (linkify-it keeps match state on the instance)."""
    md: MarkdownIt | None = getattr(_local, "md", None)
    if md is None:
        md = MarkdownIt("commonmark", {"linkify": True}).enable(
            ["linkify", "table", "strikethrough"]
        )
        # keep backslash escapes as their own ``text_special`` tokens: "\[^1]" is
        # text on GitHub, "[^1]" is a footnote reference (see _inline_violations)
        md.disable("text_join")
        # GitHub autolinks only scheme://, www. and e-mail addresses; "utils.py" and
        # "//host" stay text there, so they must stay text here too (www. and
        # e-mail are caught by the text rules below)
        linkify = md.linkify
        assert linkify is not None  # linkify-it-py is a pinned dependency
        linkify.set({"fuzzy_link": False, "fuzzy_email": False})
        linkify.add("//", None)
        _local.md = md
    return md


# --- text rules (applied to rendered text outside code) --------------------------

# "@" before a letter or digit pings a user or team (whatever precedes it: GitHub's
# own rule treats "é" as a boundary); before any e-mail domain character
# ("a@-evil.com", "a@_x.com") it can form an e-mail autolink
_MENTION = re.compile(r"@[A-Za-z0-9._-]")
# #12, owner/repo#12 and GH-12 link to (and leave a backlink on) an issue or PR
_REFERENCE = re.compile(r"#[0-9]|(?<![A-Za-z0-9_])GH-[0-9]", re.IGNORECASE)
_BARE_URL = re.compile(
    # no lookbehind on www.: GitHub's extended autolink starts after "_", "*", "~", "("
    r"(?:https?|ftp)://|www\.|(?<![A-Za-z0-9_])(?:mailto|xmpp):",
    re.IGNORECASE,
)
_TAG = re.compile(r"<[^<>]*>")
# a GFM footnote reference ("[^1]"): markdown-it does not model footnotes, and on
# GitHub the definition's body renders as live markdown (even when indented)
_FOOTNOTE = "[^"
# GitHub closes an issue when a merged commit message or a PR body says "fixes #12",
# "Closes owner/repo#3", "resolved: GH-4" or "fixes https://github.com/o/r/issues/5"
CLOSING_REF = re.compile(
    r"\b(?:close[sd]?|fix(?:e[sd])?|resolve[sd]?)\b[\s:]*"
    r"(?:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+#[0-9]|#[0-9]|GH-[0-9]|(?:https?://|www\.))",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Violation:
    kind: str  # html | link | image | mention | reference | url | footnote | size | parse
    detail: str


def _text_violations(text: str) -> list[Violation]:
    out = []
    for kind, pattern in (("mention", _MENTION), ("reference", _REFERENCE), ("url", _BARE_URL)):
        m = pattern.search(text)
        if m:
            out.append(Violation(kind, text[max(0, m.start() - 20) : m.end() + 20]))
    return out


def _html_violations(content: str, allowed: frozenset[str] = LAYOUT_TAGS) -> list[Violation]:
    """Raw HTML: every tag must be a bare layout tag, and the text between tags
    (GitHub renders it, entities decoded) must pass the text rules."""
    out = [Violation("html", tag[:80]) for tag in _TAG.findall(content) if tag not in allowed]
    rest = _TAG.sub(" ", content)
    if "<" in rest:  # an unterminated tag or comment: not something the layout writes
        out.append(Violation("html", rest[rest.index("<") :][:80]))
    return out + _text_violations(html.unescape(rest))


def _inline_violations(
    children: Sequence[Token], trusted: frozenset[str], allowed: frozenset[str] = LAYOUT_TAGS
) -> list[Violation]:
    out: list[Violation] = []
    run: list[str] = []  # adjacent text tokens render as one text node
    raw: list[str] = []  # the same, an escaped character standing for itself only

    def flush() -> None:
        if run:
            out.extend(_text_violations("".join(run)))
            joined = "".join(raw)
            if _FOOTNOTE in joined:
                at = joined.index(_FOOTNOTE)
                out.append(Violation("footnote", joined[max(0, at - 20) : at + 20]))
            run.clear()
            raw.clear()

    for tok in children:
        if tok.type in ("text", "text_special"):
            run.append(tok.content)
            raw.append(tok.content if tok.type == "text" else "\x00")
            continue
        flush()
        if tok.type == "html_inline":
            if tok.content not in allowed:
                out.append(Violation("html", tok.content[:80]))
        elif tok.type == "link_open":
            href = str(tok.attrs.get("href", ""))
            if href not in trusted:
                out.append(Violation("link", href[:120]))
        elif tok.type == "image":
            src = str(tok.attrs.get("src", ""))
            if src not in trusted:
                out.append(Violation("image", src[:120]))
            if tok.children:  # the alt text renders too
                out.extend(_inline_violations(tok.children, trusted, allowed))
        # code_inline is code; softbreak / hardbreak / emphasis tokens end a text node
    flush()
    return out


def check(
    body: str, trusted_links: Iterable[str] = (), *, allowed_tags: Iterable[str] = LAYOUT_TAGS
) -> list[Violation]:
    """What would render live in ``body`` outside code and is not the layout's own.

    ``allowed_tags``: the raw HTML the body may carry (the layout's own tags by
    default). The sanitizer checks model text with none: a ``<details>`` that
    a mis-paired code span let out is model HTML, not layout."""
    allowed = frozenset(allowed_tags)
    if len(body) > MAX_BODY_CHARS:
        return [Violation("size", str(len(body)))]
    md = _parser()
    trusted = frozenset(md.normalizeLink(u) for u in trusted_links) | frozenset(trusted_links)
    out: list[Violation] = []
    for tok in md.parse(body):
        if tok.type == "html_block":
            out.extend(_html_violations(tok.content, allowed))
        elif tok.type == "inline" and tok.children:
            out.extend(_inline_violations(tok.children, trusted, allowed))
        # fence and code_block tokens are code: nothing in them renders live
    return out


# --- the safe fallback -------------------------------------------------------------

_INVISIBLE_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn"})


def _plain(text: str) -> str:
    """Text for a code block: NFC, one kind of newline, no control or format characters."""
    text = unicodedata.normalize("NFC", str(text)).replace("\r\n", "\n").replace("\r", "\n")
    text = text.expandtabs(4)
    return "".join(
        c for c in text if c == "\n" or unicodedata.category(c) not in _INVISIBLE_CATEGORIES
    )


def _longest_backtick_run(text: str) -> int:
    best = run = 0
    for c in text:
        run = run + 1 if c == "`" else 0
        best = max(best, run)
    return best


def fence_untrusted(text: str, max_chars: int | None = None) -> str:
    """``text`` as a code block that no line of it can close.

    The fence is one backtick longer than the longest backtick run in the text
    (at least three), so no line inside is a closing fence, and nothing inside a
    code block renders: no HTML, link, mention or reference. Callers place the
    result on its own lines, at column 0, after a blank line.
    """
    body = _plain(text)
    if max_chars is not None and len(body) > max_chars:
        body = body[: max(0, max_chars - 1)] + "…"
    ticks = "`" * max(3, _longest_backtick_run(body) + 1)
    return f"{ticks}\n{body}\n{ticks}"


def plain_fallback(body: str) -> str:
    """The whole body as plain text under a fixed note: always safe to post."""
    return f"{PLAIN_NOTE}\n\n{fence_untrusted(body, MAX_BODY_CHARS - 1000)}"


# --- the guard ---------------------------------------------------------------------


class Guarded(str):
    """A body that passed ``guard``, carrying the trusted links it was checked with,
    so a re-check at the client (the last step before the network) accepts them."""

    trusted_links: frozenset[str]

    def __new__(cls, value: str, trusted_links: Iterable[str] = ()) -> Guarded:
        obj = super().__new__(cls, value)
        obj.trusted_links = frozenset(trusted_links)
        return obj


_lock = threading.Lock()
_fallbacks: dict[str, int] = {}


def fallback_counts() -> dict[str, int]:
    """Fallbacks by posting place since process start (``ido_comment_guard_fallback_total``)."""
    with _lock:
        return dict(_fallbacks)


def metric_lines() -> list[str]:
    """Prometheus exposition lines for this process's fallback counter."""
    lines = [
        f"# HELP {METRIC} Comment bodies the render guard replaced with a safe fallback "
        "(this process).",
        f"# TYPE {METRIC} counter",
    ]
    for where, n in sorted(fallback_counts().items()):
        lines.append(f'{METRIC}{{where="{where}"}} {n}')
    return lines


def _count(where: str, problems: list[Violation]) -> None:
    with _lock:
        _fallbacks[where] = _fallbacks.get(where, 0) + 1
    logger.warning(
        "%s where=%s violations=%s",
        METRIC,
        where,
        ", ".join(f"{v.kind}:{v.detail!r}" for v in problems[:5]),
    )


def _safe_check(body: str, trusted: frozenset[str]) -> list[Violation] | None:
    """``check``, or None when the check itself failed (treated as a reject)."""
    try:
        return check(body, trusted)
    except Exception:  # noqa: BLE001 - the guard must never raise
        logger.exception("render guard: check failed")
        return None


def guard(
    body: str,
    trusted_links: Iterable[str] = (),
    *,
    fallback: Callable[[], str] | str | None = None,
    where: str = "comment",
) -> str:
    """``body`` if it renders nothing live but the layout's own, else a safe fallback.

    ``trusted_links``: exact link and image targets the layout built (a body that
    already went through ``guard`` brings its own along). ``fallback``: the same
    comment with every untrusted field fenced (a string, or a function building
    it); it is used only if it passes the check itself, and the whole body in one
    code block is used otherwise. Never raises, never returns an empty post.
    """
    trusted = frozenset(trusted_links) | getattr(body, "trusted_links", frozenset())
    text = str(body)
    problems = _safe_check(text, trusted)
    if problems == []:
        return Guarded(text, trusted) if trusted else text
    problems = problems or [Violation("parse", "check failed")]
    _count(where, problems)
    if fallback is not None:
        try:
            alt = fallback() if callable(fallback) else fallback
        except Exception:  # noqa: BLE001 - a broken fallback falls through to plain text
            logger.exception("render guard: fallback for %s failed", where)
            alt = None
        if alt is not None and _safe_check(str(alt), trusted) == []:
            return Guarded(str(alt), trusted) if trusted else str(alt)
    return plain_fallback(text)


_TITLE_BREAKS = (("@", "@\u200d"), ("#", "#\u200d"), ("://", ":\u200d//"), ("www.", "www\u200d."))


def guard_title(title: str, *, where: str = "title") -> str:
    """A pull request title: one plain line. GitHub links #N, @mentions and URLs
    in titles too; any of them is broken with a zero-width joiner."""
    text = " ".join(_plain(title).split())
    problems = _text_violations(text)
    if not problems:
        return text
    _count(where, problems)
    for old, new in _TITLE_BREAKS:
        text = text.replace(old, new)
    return re.sub(r"(?<![A-Za-z0-9_])(GH)(?=-[0-9])", "\\1\u200d", text, flags=re.IGNORECASE)


def guard_check_output(output: dict, *, where: str = "check_run") -> dict:
    """A check run's ``output`` (PR #40's check run): ``title`` and every
    annotation's ``title`` are plain titles, ``summary`` and ``text`` are
    markdown bodies through ``guard``, every annotation ``message`` and
    ``raw_details`` plain line by line. The check run page renders ``summary``
    and ``text`` as markdown, so they get the same check as a comment."""
    out = dict(output)
    if "title" in out:
        out["title"] = guard_title(str(out["title"]), where=f"{where}_title")
    for key in ("summary", "text"):
        if key in out:
            out[key] = guard(out[key], where=f"{where}_{key}")
    if "annotations" in out:
        annotations = []
        for a in out["annotations"]:
            a = dict(a)
            if "title" in a:
                a["title"] = guard_title(str(a["title"]), where=f"{where}_annotation")
            for key in ("message", "raw_details"):
                if key in a:
                    a[key] = "\n".join(
                        guard_title(line, where=f"{where}_annotation")
                        for line in _plain(str(a[key])).split("\n")
                    )
            annotations.append(a)
        out["annotations"] = annotations
    return out


_CLOSING_WORD = re.compile(r"\b(c)(?=los)|\b(f)(?=ix)|\b(r)(?=esolv)", re.IGNORECASE)


def guard_commit_message(message: str, *, where: str = "commit_message") -> str:
    """A git commit message: every line made plain like a title (no live #N,
    @mention or URL), and no closing keyword left in front of a reference, so a
    merged commit can never close or cross-reference an issue."""
    text = "\n".join(guard_title(line, where=where) for line in _plain(message).split("\n"))
    while (m := CLOSING_REF.search(text)) is not None:  # defence in depth
        text = (
            text[: m.start()] + _CLOSING_WORD.sub("\\g<0>\u200d", m.group(0), 1) + text[m.end() :]
        )
    return text

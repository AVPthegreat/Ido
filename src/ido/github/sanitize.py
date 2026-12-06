"""Comment sanitization v2 — denylist strip + markdown allowlist (Phase 2).

LLM output is untrusted; posted comments are the only text that leaves Ido.
Fenced code blocks are kept verbatim (review evidence must be exact, and
GitHub renders fences as code, not HTML). Everything else gets two passes:

1. Denylist strip: raw HTML, HTML comments (hidden payloads), images,
   markdown/autolinks, @mentions, control characters.
2. Allowlist: each line must be one of the constructs we actually emit
   (headings, bold/italic, inline code, lists, blockquotes, horizontal
   rules, plain text). Anything else is flattened — tables, footnotes,
   HTML-ish leftovers cannot pass through as live markup.
"""

from __future__ import annotations

import re

MAX_COMMENT_CHARS = 4000

_HTML_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_AUTOLINK_RE = re.compile(r"(?:https?://|www\.)\S*", re.IGNORECASE)
# stripped after a backtick too: a backtick with no partner is plain text
_MENTION_RE = re.compile(r"(?<!\w)@[A-Za-z0-9_-]+")
# "@" written as an HTML entity renders as a plain "@" and would still ping
_AT_ENTITY_RE = re.compile(r"&(?:#0*64|#x0*40|commat);", re.IGNORECASE)
# GitHub cross-references (#12, owner/repo#12, GH-12) link to, and leave a
# backlink on, an issue or PR, possibly in another repository (same rules as #40)
_ISSUE_REF_RE = re.compile(r"#(?=[0-9])")
_GH_REF_RE = re.compile(r"(?<![A-Za-z0-9_])(GH)(?=-[0-9])", re.IGNORECASE)
# any character reference left after the "@" decode is rendered literally, so
# no entity can spell out a mention or a reference (&#35;12 renders as "#12")
_ENTITY_RE = re.compile(r"&(?!amp;)(?=#?[A-Za-z0-9]+;)")
ZWJ = "\u200d"
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_EXCESS_NEWLINES_RE = re.compile(r"\n{3,}")

# --- allowlist (line shapes) -----------------------------------------------
_HEADING_RE = re.compile(r"^#{1,4} \S")
_FENCE_RE = re.compile(r"^```")
_LIST_RE = re.compile(r"^\s*(?:[-*+] |\d{1,2}\. )")
_QUOTE_RE = re.compile(r"^>\s?")
_HR_RE = re.compile(r"^(?:---+|\*\*\*+|___+)\s*$")

# --- fences (CommonMark 4.5) -------------------------------------------------
_OPEN_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")


def _match_open(line: str) -> tuple[str, str] | None:
    """(fence marker, info string) when ``line`` opens a fenced code block.

    A backtick fence's info string cannot contain a backtick: "```x``` is the
    API" is a code span on a text line, not a fence opener.
    """
    m = _OPEN_FENCE_RE.match(line)
    if not m:
        return None
    marker, info = m.group(1), m.group(2)
    if marker[0] == "`" and "`" in info:  # CommonMark: not a fence
        return None
    return marker, info.strip()


def _closes(line: str, marker: str) -> bool:
    """A closing fence: same character, at least as long, nothing after it but spaces."""
    m = _OPEN_FENCE_RE.match(line)
    if not m:
        return False
    run = m.group(1)
    return run[0] == marker[0] and len(run) >= len(marker) and not m.group(2).strip()


def _allowed_line(line: str) -> str:
    stripped = line.rstrip()
    if not stripped:
        return stripped
    if (
        _HEADING_RE.match(stripped)
        or _FENCE_RE.match(stripped)
        or _LIST_RE.match(stripped)
        or _QUOTE_RE.match(stripped)
        or _HR_RE.match(stripped)
    ):
        return stripped
    # plain text: leading markdown metacharacters that would start an
    # unwanted construct get flattened, and pipes are escaped so GitHub
    # never interprets the line as a table row
    return stripped.lstrip("#>|").replace("|", "\\|")


def _text_line(line: str) -> str:
    out = _allowed_line(_denylist(line))
    # a text line must never open a fence, not even once its indent is gone:
    # a stray opener would pair with a later fence and turn kept code live
    if _match_open(out.lstrip()) is not None:
        out = "\\" + out.lstrip()
    return out


def _open_fence(text: str) -> str | None:
    """The fence still open at the end of ``text`` (CommonMark rules), or None."""
    marker: str | None = None
    for line in text.splitlines():
        if marker is None:
            opened = _match_open(line)
            marker = opened[0] if opened is not None else None
        elif _closes(line, marker):
            marker = None
    return marker


def _denylist(text: str) -> str:
    out = _HTML_COMMENT_RE.sub("", text)
    out = _IMG_RE.sub("", out)
    out = _MD_LINK_RE.sub(r"\1", out)  # [label](url) -> label
    out = _HTML_RE.sub("", out)
    out = _AUTOLINK_RE.sub("", out)
    out = _AT_ENTITY_RE.sub("@", out)
    out = _ENTITY_RE.sub("&amp;", out)
    out = _MENTION_RE.sub("", out)
    out = _ISSUE_REF_RE.sub("#" + ZWJ, out)
    out = _GH_REF_RE.sub(lambda m: m.group(1) + ZWJ, out)
    out = _CONTROL_RE.sub("", out)
    return _EXCESS_NEWLINES_RE.sub("\n\n", out)


def sanitize_comment(text: str, *, max_chars: int = MAX_COMMENT_CHARS) -> str:
    lines = text.splitlines()
    out_lines: list[str] = []
    fence_buffer: list[str] | None = None
    marker = ""
    for line in lines:
        opened = _match_open(line) if fence_buffer is None else None
        if opened is not None:
            marker = opened[0]
            # kept at column 0: an indented opener under a list item would
            # open inside that item, and the item's end would end the fence
            fence_buffer = [line.strip()]
            continue
        if fence_buffer is not None:
            if _closes(line, marker):
                out_lines.extend([*fence_buffer, line.strip()])
                fence_buffer = None
            else:
                fence_buffer.append(line.rstrip())
            continue
        out_lines.append(_text_line(line))
    if fence_buffer is not None:  # unterminated fence: sanitize it after all
        out_lines.extend(_text_line(fence_line) for fence_line in fence_buffer)

    result = "\n".join(out_lines).strip()
    if len(result) > max_chars:
        result = result[: max_chars - 1].rstrip() + "…"
        open_marker = _open_fence(result)
        if open_marker is not None:  # the cut went through a kept fence: close it
            result += "\n" + open_marker
    return result


# --- layout helpers (same names and signatures as #40) ------------------------


def escape_table_pipes(text: str) -> str:
    """Make every ``|`` an escaped pipe (a pipe after an even number of
    backslashes, zero included, gets one more), so no table cell can end."""
    return re.sub(r"(?<!\\)((?:\\\\)*)\|", r"\1\\|", text)


def one_line(text: str, max_chars: int) -> str:
    """Untrusted text (a title) for a trusted layout line: sanitized, and one line.

    Newlines collapse to spaces before sanitizing, so no fence or other block
    construct can form, and no HTML, mention, reference or link survives.
    """
    out = sanitize_comment(" ".join(str(text).split()), max_chars=max_chars)
    return escape_table_pipes(" ".join(out.split()))


def labelled(label: str, block: str) -> list[str]:
    """Layout lines for ``**label:** block``, ``block`` being ``sanitize_comment`` output.

    A fence that starts mid-line opens nothing: placed after a label, a
    re-kept code block's body would render as live markdown. So anything but
    one plain line goes on its own paragraph, its fences at column 0.
    """
    if "\n" in block or _match_open(block) is not None:
        return ["", f"**{label}**", "", block]
    return ["", f"**{label}:** {block}"]

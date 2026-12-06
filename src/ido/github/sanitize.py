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
_AUTOLINK_RE = re.compile(r"https?://\S+")
_MENTION_RE = re.compile(r"(?<![\w`])@[A-Za-z0-9_-]+")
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
    out = _MENTION_RE.sub("", out)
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

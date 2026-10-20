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
    for line in lines:
        if fence_buffer is None and _FENCE_RE.match(line):
            fence_buffer = [line.rstrip()]
            continue
        if fence_buffer is not None:
            fence_buffer.append(line.rstrip())
            if _FENCE_RE.match(line):
                out_lines.extend(fence_buffer)
                fence_buffer = None
            continue
        out_lines.append(_allowed_line(_denylist(line)))
    if fence_buffer is not None:  # unterminated fence: sanitize it after all
        out_lines.extend(_allowed_line(_denylist(fence_line)) for fence_line in fence_buffer)

    result = "\n".join(out_lines).strip()
    if len(result) > max_chars:
        result = result[: max_chars - 1].rstrip() + "…"
    return result

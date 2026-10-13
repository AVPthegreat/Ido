"""Comment sanitization before anything LLM-generated reaches GitHub.

Phase 1 scope (full allowlist parser is Phase 2): strip raw HTML, images,
links, and @mentions; cap length. LLM output is untrusted — a finding body
must never carry executable HTML or ping a random user.
"""

from __future__ import annotations

import re

_HTML_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_AUTOLINK_RE = re.compile(r"https?://\S+")
_MENTION_RE = re.compile(r"(?<![\w`])@[A-Za-z0-9_-]+")
_EXCESS_NEWLINES_RE = re.compile(r"\n{3,}")

MAX_COMMENT_CHARS = 4000


def sanitize_comment(text: str, *, max_chars: int = MAX_COMMENT_CHARS) -> str:
    out = _IMG_RE.sub("", text)
    out = _MD_LINK_RE.sub(r"\1", out)  # [label](url) -> label
    out = _HTML_RE.sub("", out)
    out = _AUTOLINK_RE.sub("", out)
    out = _MENTION_RE.sub("", out)
    out = _EXCESS_NEWLINES_RE.sub("\n\n", out)
    out = out.strip()
    if len(out) > max_chars:
        out = out[: max_chars - 1].rstrip() + "…"
    return out

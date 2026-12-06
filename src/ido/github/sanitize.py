"""Comment sanitization v3: re-fenced code + denylist strip + markdown allowlist.

LLM output is untrusted; posted comments are the only text that leaves Ido.

Code blocks: the model's fences are never passed through. Fences are found
with CommonMark's rules (0-3 spaces of indent, ``` or ~~~, a closing fence of
the same character at least as long, nothing after it but spaces), and every
block is re-emitted with our own backtick fence, longer than any backtick run
inside it (``fence()``). A line that "closes" a model fence in some renderer
but not in ours can therefore never turn the rest of the block into live
markdown. An unterminated fence runs to the end of the text, as in CommonMark,
and is closed by us.

Everything outside code blocks gets three passes, per line:

1. Denylist strip: HTML comments, images, markdown links (label kept), raw
   HTML, bare URLs, control characters.
2. Inline neutralisation outside real code spans: ``@`` mentions (users and
   ``@org/team``) get a zero-width joiner after the ``@`` so GitHub never
   pings; issue/PR cross-references (``#12``, ``owner/repo#12``, ``GH-12``)
   get one after the ``#`` (or ``GH``) so GitHub links nothing and leaves no
   backlink on another repository's issue; HTML character references are
   rendered literally (``&amp;``) so none can spell out a mention or a
   reference; ``[`` and ``<`` are backslash-escaped so no link, image, footnote
   or HTML can form; a backtick run without a partner on the same line is
   escaped so no code span can open on one line and close on another (this
   keeps our idea of "inside a code span" identical to GitHub's).
3. Allowlist: each line must be one of the constructs we emit (headings,
   bold/italic, inline code, lists, blockquotes, horizontal rules, plain
   text). Anything else is flattened; pipes are escaped so no table forms.
   A line of only ``=`` or only ``-`` under a text line (or first in the
   block) is escaped, so no setext heading forms.

``code_span()`` and ``one_line()`` are the helpers for PR-derived text (paths,
titles, keys) placed into trusted layout lines. ``labelled()`` places a
sanitized block after a bold label: inline only when it is one plain line,
otherwise as its own paragraph (a fence that starts mid-line is not a fence).
"""

from __future__ import annotations

import re

MAX_COMMENT_CHARS = 4000

_HTML_RE = re.compile(r"</?[a-zA-Z][^>]*>")
_HTML_COMMENT_RE = re.compile(r"<!--.*?-->", re.DOTALL)
_IMG_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_MD_LINK_RE = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_AUTOLINK_RE = re.compile(r"(?:https?://|www\.)\S*", re.IGNORECASE)
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
# "@" written as an HTML entity renders as a plain "@" and would still ping
_AT_ENTITY_RE = re.compile(r"&(?:#0*64|#x0*40|commat);", re.IGNORECASE)
_MENTION_AT_RE = re.compile(r"@(?=[A-Za-z0-9])")
# GitHub cross-references (#12, owner/repo#12, GH-12) link to, and leave a
# backlink on, an issue or PR, possibly in another repository
_ISSUE_REF_RE = re.compile(r"#(?=[0-9])")
_GH_REF_RE = re.compile(r"(?<![A-Za-z0-9_])(GH)(?=-[0-9])", re.IGNORECASE)
# any character reference left after the "@" decode: rendered literally, so no
# entity can spell out a mention or a reference (&#35;12 renders as "#12")
# ("&amp;" itself is left alone, so neutralising twice changes nothing)
_ENTITY_RE = re.compile(r"&(?!amp;)(?=#?[A-Za-z0-9]+;)")
ZWJ = "‍"

# --- fences (CommonMark 4.5) --------------------------------------------------
_OPEN_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_BACKTICK_RUN_RE = re.compile(r"`+")
_INFO_RE = re.compile(r"[A-Za-z0-9_+.#-]{1,40}")

# --- allowlist (line shapes) ----------------------------------------------------
_HEADING_RE = re.compile(r"^#{1,4} \S")
_LIST_RE = re.compile(r"^\s*(?:[-*+] |\d{1,2}\. )")
_QUOTE_RE = re.compile(r"^>\s?")
_HR_RE = re.compile(r"^(?:---+|\*\*\*+|___+)\s*$")
# CommonMark 4.3: a line of only "=" or only "-" (up to 3 spaces of indent,
# trailing spaces) under a paragraph line turns that line into a heading
_SETEXT_RE = re.compile(r"^ {0,3}(?:=+|-+) *$")
_ASCII_PUNCT = set("!\"#$%&'()*+,-./:;<=>?@[\\]^_`{|}~")


# --- public helpers -------------------------------------------------------------


def fence(body: str, info: str = "", *, min_ticks: int = 3) -> list[str]:
    """A fenced block whose backtick fence is longer than any backtick run inside
    it, and at least ``min_ticks`` long."""
    clean = _CONTROL_RE.sub("", body).rstrip("\n")
    ticks = "`" * max(3, min_ticks, longest_backtick_run(clean) + 1)
    # the info string is ours to vet too: only a plain language word survives
    return [f"{ticks}{_safe_info(info)}", clean, ticks]


def longest_backtick_run(text: str) -> int:
    return max((len(m) for m in _BACKTICK_RUN_RE.findall(text)), default=0)


MAX_BACKTICK_RUN = 16


def shorten_backtick_runs(text: str, limit: int = MAX_BACKTICK_RUN) -> str:
    """Replace every run of more than ``limit`` backticks with a short note (`` `×262``).

    Quoted code and paths go into inline code spans and fences whose backtick
    run must be longer than any run inside; one hostile quote of 300 backticks
    would otherwise make a 301-character fence and eat the comment's budget.
    """
    return _BACKTICK_RUN_RE.sub(
        lambda m: m.group(0) if len(m.group(0)) <= limit else f"`×{len(m.group(0))}", text
    )


def layout_details_open(text: str) -> int:
    """How many ``<details>`` blocks our own layout left open at the end of ``text``.

    Only a whole ``<details>`` / ``</details>`` line outside a fenced block
    counts (that is how the layout writes them); the same text inside a quoted
    line or a code block is content, not layout.
    """
    depth = 0
    marker: str | None = None
    for line in text.splitlines():
        if marker is not None:
            if _closes(line, marker):
                marker = None
            continue
        opened = _match_open(line)
        if opened is not None:
            marker = opened[0]
        elif line == "<details>":
            depth += 1
        elif line == "</details>" and depth:
            depth -= 1
    return depth


def code_span(text: str, max_chars: int = 200) -> str:
    """Untrusted text (a path, a key) as one inline code span nothing can break out of."""
    clean = _CONTROL_RE.sub("", " ".join(str(text).split()))[:max_chars]
    longest = max((len(m) for m in _BACKTICK_RUN_RE.findall(clean)), default=0)
    ticks = "`" * (longest + 1)
    pad = " " if clean.startswith("`") or clean.endswith("`") else ""
    return f"{ticks}{pad}{clean}{pad}{ticks}"


def labelled(label: str, block: str) -> list[str]:
    """Layout lines for ``**label:** block``, ``block`` being ``sanitize_comment`` output.

    A sanitized block can be several lines (a list, a re-fenced code block).
    Placed after a label on the same line, a fence opener is no longer at the
    start of a line: it opens nothing, the code body renders as live markdown
    and the closing fence opens a new block that swallows the rest of the
    comment. So anything but one plain line goes on its own paragraph.
    """
    if "\n" in block or _match_open(block) is not None:
        return ["", f"**{label}**", "", block]
    return ["", f"**{label}:** {block}"]


def escape_table_pipes(text: str) -> str:
    """Make every ``|`` an escaped pipe for a GFM table cell.

    GFM splits a row on a pipe unless the pipe is backslash-escaped, and a
    backslash escapes the character after it: ``\\\\|`` is an escaped
    backslash followed by a live pipe. So a pipe preceded by an even number
    of backslashes (zero included) gets one more.
    """
    return re.sub(r"(?<!\\)((?:\\\\)*)\|", r"\1\\|", text)


def one_line(text: str, max_chars: int) -> str:
    """Untrusted text for a heading, a list item or a table cell.

    Sanitized, one line (newlines and tabs collapse to spaces), runs of more
    than 16 backticks shortened (shorten_backtick_runs), and safe in a
    table cell: no pipe can end the cell, whatever backslashes precede it.
    """
    out = sanitize_comment(shorten_backtick_runs(" ".join(str(text).split())), max_chars=max_chars)
    return escape_table_pipes(" ".join(out.split()))


def open_fence(text: str) -> str | None:
    """The fence that is still open at the end of ``text`` (CommonMark rules), or None."""
    marker: str | None = None
    for line in text.splitlines():
        if marker is None:
            opened = _match_open(line)
            if opened is not None:
                marker = opened[0]
        elif _closes(line, marker):
            marker = None
    return marker


def first_code_block(text: str) -> tuple[str, str | None, str]:
    """(the text without its first fenced block, that block's code or None, its info word).

    Fences are matched with CommonMark's rules; an unterminated fence runs to
    the end of the text. The code is raw: re-fence it with ``fence()``.
    """
    lines = text.splitlines()
    for i, line in enumerate(lines):
        opened = _match_open(line)
        if opened is None:
            continue
        marker, info = opened
        j = i + 1
        while j < len(lines) and not _closes(lines[j], marker):
            j += 1
        prose = "\n".join(lines[:i] + lines[j + 1 :]).strip()
        return prose, "\n".join(lines[i + 1 : j]), _safe_info(info)
    return text.strip(), None, ""


# --- fence parsing --------------------------------------------------------------


def _match_open(line: str) -> tuple[str, str] | None:
    """(fence marker, info string) when ``line`` opens a fenced code block."""
    m = _OPEN_FENCE_RE.match(line)
    if not m:
        return None
    marker, info = m.group(1), m.group(2)
    if marker[0] == "`" and "`" in info:  # CommonMark: not a fence
        return None
    return marker, info.strip()


def _closes(line: str, marker: str) -> bool:
    m = _OPEN_FENCE_RE.match(line)
    if not m:
        return False
    run = m.group(1)
    return run[0] == marker[0] and len(run) >= len(marker) and not m.group(2).strip()


def _safe_info(info: str) -> str:
    """The info string's language word, if it is a plain identifier ("python", "suggestion")."""
    word = info.split()[0] if info.split() else ""
    return word if _INFO_RE.fullmatch(word) else ""


# --- inline text ----------------------------------------------------------------


def _segments(line: str) -> list[tuple[bool, str]]:
    """Split a line into (is_code_span, text) the way CommonMark finds code spans.

    Backslash escapes outside code spans are honoured (an escaped backtick
    opens nothing). A backtick run with no partner of the same length later
    on the line is literal text and is returned escaped, so it cannot pair
    with a run on another line.
    """
    out: list[tuple[bool, str]] = []
    buf: list[str] = []
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if ch == "\\" and i + 1 < n and line[i + 1] in _ASCII_PUNCT:
            buf.append(line[i : i + 2])
            i += 2
            continue
        if ch != "`":
            buf.append(ch)
            i += 1
            continue
        j = i
        while j < n and line[j] == "`":
            j += 1
        run = j - i
        close = None
        for m in _BACKTICK_RUN_RE.finditer(line, j):
            if len(m.group(0)) == run:
                close = m
                break
        if close is None:
            buf.append("\\`" * run)
            i = j
            continue
        if buf:
            out.append((False, "".join(buf)))
            buf = []
        out.append((True, line[i : close.end()]))
        i = close.end()
    if buf:
        out.append((False, "".join(buf)))
    return out


def _neutralise_text(text: str) -> str:
    out = _AT_ENTITY_RE.sub("@", text)
    out = _ENTITY_RE.sub("&amp;", out)
    out = _MENTION_AT_RE.sub("@" + ZWJ, out)
    out = _ISSUE_REF_RE.sub("#" + ZWJ, out)
    out = _GH_REF_RE.sub(lambda m: m.group(1) + ZWJ, out)
    # escape link/image/footnote openers and HTML, unless already escaped
    return re.sub(r"(?<!\\)((?:\\\\)*)([\[<])", r"\1\\\2", out)


def _inline(line: str) -> str:
    return "".join(seg if code else _neutralise_text(seg) for code, seg in _segments(line))


def _denylist(text: str) -> str:
    out = _HTML_COMMENT_RE.sub("", text)
    out = _IMG_RE.sub("", out)
    out = _MD_LINK_RE.sub(r"\1", out)  # [label](url) -> label
    out = _HTML_RE.sub("", out)
    out = _AUTOLINK_RE.sub("", out)
    # removing HTML, a link or a control character between two backtick runs
    # joins them ("`"*16 + "<b>" + "`"*16): shorten what the removals built, so
    # no text line holds a run longer than MAX_BACKTICK_RUN + 1 ("`×N" included)
    return shorten_backtick_runs(_CONTROL_RE.sub("", out))


def _allowed_line(line: str) -> str:
    stripped = line.rstrip()
    if not stripped:
        return stripped
    if (
        _HEADING_RE.match(stripped)
        or _LIST_RE.match(stripped)
        or _QUOTE_RE.match(stripped)
        or _HR_RE.match(stripped)
    ):
        out = stripped
    else:
        # plain text: leading markdown metacharacters that would start an
        # unwanted construct get flattened
        out = stripped.lstrip("#>|")
    # a text line must never become a fence opener (code-span escaping already
    # covers backticks; tildes need it here), not even once its indent is gone:
    # "    ~~~" opens nothing, but the block is stripped (and may be re-indented
    # or joined) after this, and "~~~" then opens a fence that swallows the rest
    if _OPEN_FENCE_RE.match(out.lstrip()):
        out = out.replace("~", "\\~", 1)
    # pipes are escaped so GitHub never interprets the line as a table row
    return escape_table_pipes(out)


def _no_setext(line: str) -> str:
    """Escape a setext underline so the text line above it stays a paragraph.

    Applied when the line follows a non-blank line, and to the block's first
    line too: the caller may place the block right under its own text line.
    An escaped "\\---" renders as the literal dashes, never as a heading.
    """
    body = line.lstrip(" ")
    return line[: len(line) - len(body)] + "\\" + body


def _text_line(line: str) -> str:
    return _allowed_line(_inline(_denylist(line)))


def sanitize_comment(text: str, *, max_chars: int = MAX_COMMENT_CHARS) -> str:
    text = _HTML_COMMENT_RE.sub("", text)  # multi-line hidden payloads
    lines = text.splitlines()
    out_lines: list[str] = []
    i = 0
    while i < len(lines):
        opened = _match_open(lines[i])
        if opened is None:
            line = _text_line(lines[i])
            if _SETEXT_RE.match(line) and (not out_lines or out_lines[-1]):
                line = _no_setext(line)
            out_lines.append(line)
            i += 1
            continue
        marker, info = opened
        indent = len(lines[i]) - len(lines[i].lstrip(" "))
        body: list[str] = []
        i += 1
        while i < len(lines) and not _closes(lines[i], marker):
            content = lines[i]
            # CommonMark removes up to the opening fence's indent from content
            strip = min(indent, len(content) - len(content.lstrip(" ")))
            body.append(content[strip:].rstrip())
            i += 1
        i += 1  # the closing fence (or the end of the text)
        out_lines.extend(fence("\n".join(body), _safe_info(info)))

    # collapse runs of blank text lines (a code block body is one element, untouched)
    kept = [ln for k, ln in enumerate(out_lines) if ln or k == 0 or out_lines[k - 1]]
    result = "\n".join(kept).strip()
    if len(result) > max_chars:
        result = _truncate(result, max_chars)
    return result


def _truncate(text: str, max_chars: int) -> str:
    """Cut to at most ``max_chars``, ending in "…", with nothing left open.

    A fence the cut went through is closed; a cut that ends on a fence's
    closing line keeps that line as it is. Outside a fence, the cut line is
    sanitized again: a code span the cut went through loses its closing
    backticks, so its content is now plain text that was never neutralised
    (a mention, a reference, an HTML tag inside the span), and its opening
    backticks would pair with whatever follows this comment. Re-running the
    text-line passes escapes the backticks and neutralises that content; on
    text that is already sanitized the passes change nothing.
    """
    budget = max_chars - 1
    while True:
        cut = text[: max(0, budget)].rstrip()
        marker = open_fence(cut)
        head, sep, last = cut.rpartition("\n")
        if marker is not None:
            out = f"{cut}…\n{marker}"
        elif open_fence(head) is not None:
            # the cut ends exactly on a fence's closing line: keep it raw (as
            # text it would be escaped and the fence would stay open, to be
            # closed by the next bare fence of the layout around this block)
            out = f"{cut}\n…"
        else:
            out = head + sep + _text_line(last) + "…"
        if len(out) <= max_chars or budget <= 0:
            return out
        budget -= len(out) - max_chars

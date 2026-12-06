"""Comment sanitization v3: normalize, neutralise structurally, then verify.

LLM output is untrusted; posted comments are the only text that leaves Ido.

1. Normalize first, before any filter: NFC, one kind of newline, no control or
   format characters (bidi overrides, zero-width characters), tabs expanded
   to spaces. Filters that run on "@\\x01victim" or a tab that later becomes
   indentation miss what the renderer sees, so nothing runs before this.
2. Fenced code blocks (CommonMark rules) are kept verbatim: review evidence
   must be exact, and nothing in a code block renders. Inline code spans
   (matched as CommonMark does, within one line) are kept verbatim too.
3. All other text is neutralised over the whole text, not line by line (raw
   HTML and link definitions can span lines): HTML tags are dropped and every
   other ``<`` is escaped; ``[label](url)`` keeps its label, images go, and every
   other ``[`` is escaped, so no link, image or link definition can form; bare
   URLs go; @mentions go, and every other ``@`` before a letter or digit, ``#N``
   and ``GH-N`` get a zero-width joiner; entities other than ``&amp;`` ``&lt;``
   ``&gt;`` render literally. Then each line must be one of the shapes we emit
   (heading, list, quote, rule, text), and no text line may open a fence.
4. Verify: the output is parsed with ``render_guard.check`` (the CommonMark
   parser the posting guard uses). If anything would render live (a code span
   or fence matched differently from the renderer), the text is sanitized
   again with code spans, then fences, treated as plain text.

Every pattern is linear; input is capped at ``MAX_INPUT_FACTOR`` times the
output limit before any of them runs.
"""

from __future__ import annotations

import re
import unicodedata

from ido.github.render_guard import check

MAX_COMMENT_CHARS = 4000
MAX_INPUT_FACTOR = 16
ZWJ = "\u200d"

# --- 1. normalization --------------------------------------------------------------

_NOT_PLAIN_ASCII = re.compile(r"[^\x20-\x7e\n]")
_INVISIBLE_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Co", "Cn"})


def normalize(text: str) -> str:
    """NFC, "\\n" newlines, tabs as spaces, no control/format/private-use characters."""
    text = str(text)
    if not _NOT_PLAIN_ASCII.search(text):
        return text
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    if "\t" in text:
        text = "\n".join(line.expandtabs(4) for line in text.split("\n"))
    if not _NOT_PLAIN_ASCII.search(text):
        return text
    return "".join(
        c for c in text if c == "\n" or unicodedata.category(c) not in _INVISIBLE_CATEGORIES
    )


# --- 2. fences (CommonMark 4.5) ----------------------------------------------------

_OPEN_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_INFO_RE = re.compile(r"[A-Za-z0-9_+.#-]{1,40}")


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


def _opener_line(marker: str, info: str) -> str:
    """A kept fence's opener at column 0 with a plain info word (the language)."""
    m = _INFO_RE.match(info)
    return marker + (m.group(0) if m else "")


# --- code spans (CommonMark 6.1), linear ---------------------------------------------


def code_spans(text: str) -> list[tuple[int, int]]:
    """(start, end) of each inline code span in ``text``, as CommonMark matches them.

    A backtick run opens a span that the next run of exactly the same length
    closes; a run with no partner is literal. Outside a span, a backslash
    escapes the first backtick of a run (the rest of the run can still open);
    inside a span backslashes are literal, so a closer is never escaped. One
    pass over the runs, with a pointer per run length: linear.
    """
    runs: list[tuple[int, int]] = []
    i, n = text.find("`"), len(text)
    while i >= 0:
        j = i
        while j < n and text[j] == "`":
            j += 1
        runs.append((i, j))
        i = text.find("`", j)
    by_len: dict[int, list[int]] = {}
    for idx, (s, e) in enumerate(runs):
        by_len.setdefault(e - s, []).append(idx)
    ptr = dict.fromkeys(by_len, 0)
    spans: list[tuple[int, int]] = []
    idx, outside_from = 0, 0  # text before ``outside_from`` belongs to earlier spans
    while idx < len(runs):
        s, e = runs[idx]
        k = s
        while k > outside_from and text[k - 1] == "\\":
            k -= 1
        if (s - k) % 2:  # escaped first backtick: the opener is the rest of the run
            s += 1
        length = e - s
        if length == 0:
            idx += 1
            continue
        same = by_len.get(length, [])
        p = ptr.get(length, 0)
        while p < len(same) and same[p] <= idx:
            p += 1
        if length in ptr:
            ptr[length] = p
        if p < len(same):
            closer = same[p]
            spans.append((s, runs[closer][1]))
            outside_from = runs[closer][1]
            idx = closer + 1
        else:
            idx += 1
    return spans


def paragraphs(lines: list[str]) -> list[tuple[int, int]]:
    """(first, last + 1) line index of each paragraph: a run of non-blank lines."""
    out, start = [], 0
    while start < len(lines):
        if not lines[start].strip():
            start += 1
            continue
        end = start
        while end < len(lines) and lines[end].strip():
            end += 1
        out.append((start, end))
        start = end
    return out


def paragraph_spans(lines: list[str]) -> list[list[tuple[int, int]]]:
    """Per line, the code spans to keep verbatim (column ranges).

    Spans are matched per paragraph, as the renderer does. A paragraph where a
    span crosses a line end keeps no span at all: its lines might be separate
    blocks (list items, headings) that pair their backticks differently.
    """
    out: list[list[tuple[int, int]]] = [[] for _ in lines]
    for start, end in paragraphs(lines):
        joined = "\n".join(lines[start:end])
        spans = code_spans(joined)
        if any("\n" in joined[s:e] for s, e in spans):
            continue
        offsets, pos = [], 0
        for line in lines[start:end]:
            offsets.append(pos)
            pos += len(line) + 1
        row = start
        for s, e in spans:
            while row + 1 < end and offsets[row + 1 - start] <= s:
                row += 1
            base = offsets[row - start]
            out[row].append((s - base, e - base))
    return out


# --- 3. neutralising text (whole text, linear patterns) ------------------------------

_SLOT_RE = re.compile("\x00([0-9]+)\x00")
_TAG_RE = re.compile(r"</?[A-Za-z][^<>]*>|<[!?][^<>]*>")
_IMG_RE = re.compile(r"!\[[^\[\]]*\]\([^()]*\)")
_MD_LINK_RE = re.compile(r"\[([^\[\]]*)\]\([^()]*\)")
_UNESCAPED_BRACKET_RE = re.compile(r"(?<!\\)((?:\\\\)*)\[")
_UNESCAPED_BACKTICK_RE = re.compile(r"(?<!\\)((?:\\\\)*)`")
_AUTOLINK_RE = re.compile(
    r"(?:(?:https?|ftp)://|www\.|(?<![A-Za-z0-9_])(?:mailto|xmpp):)[^\s\x00]*", re.IGNORECASE
)
# "@" written as an HTML entity renders as a plain "@" and would still ping
_AT_ENTITY_RE = re.compile(r"&(?:#0*64|#x0*40|commat);", re.IGNORECASE)
# any other character reference renders literally ("&#35;12" must not render "#12")
_ENTITY_RE = re.compile(r"&(?!(?:amp|lt|gt);)(?=#?[A-Za-z0-9]+;)", re.IGNORECASE)
# a mention: "@" not after an ASCII letter or digit (GitHub's own boundary: "café@x" pings)
_MENTION_RE = re.compile(r"(?<![A-Za-z0-9_])@[A-Za-z0-9_-]+(?:/[A-Za-z0-9_.-]+)?")
_AT_RE = re.compile(r"@(?=[A-Za-z0-9._-])")  # what is left: e-mail addresses ("a@-x.com" too)
# GitHub cross-references (#12, owner/repo#12, GH-12) link to, and leave a
# backlink on, an issue or PR, possibly in another repository (same rules as #40)
_ISSUE_REF_RE = re.compile(r"#(?=[0-9])")
_GH_REF_RE = re.compile(r"(GH)(?=-[0-9])", re.IGNORECASE)  # conservative: any GH-N
_EXCESS_NEWLINES_RE = re.compile(r"\n{3,}")


def _neutralise(text: str) -> str:
    """Every inline construct that could render live, made inert (code already set aside)."""
    out = _TAG_RE.sub("", text)
    out = out.replace("<", "&lt;")
    out = _AT_ENTITY_RE.sub("@", out)
    out = _ENTITY_RE.sub("&amp;", out)
    out = _IMG_RE.sub("", out)
    out = _MD_LINK_RE.sub(r"\1", out)  # [label](url) -> label
    out = _UNESCAPED_BRACKET_RE.sub(r"\1\\[", out)
    out = _AUTOLINK_RE.sub("", out)
    out = _MENTION_RE.sub("", out)
    out = _AT_RE.sub("@" + ZWJ, out)
    out = _ISSUE_REF_RE.sub("#" + ZWJ, out)
    out = _GH_REF_RE.sub(lambda m: m.group(1) + ZWJ, out)
    # last: every backtick left here is outside a kept span, so it is literal
    # already; escaped, it stays literal whatever is deleted, cut or joined later
    # (a deleted "@x" between two runs would merge them and re-pair the rest)
    return _UNESCAPED_BACKTICK_RE.sub(r"\1\\`", out)


def _denylist(text: str) -> str:
    """``_neutralise`` for a piece of text known to hold no code (kept for callers)."""
    return _EXCESS_NEWLINES_RE.sub("\n\n", _neutralise(normalize(text)))


# --- allowlist (line shapes) -----------------------------------------------------------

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
    return escape_table_pipes(stripped.lstrip("#>|").lstrip(ZWJ))


def _no_opener(line: str) -> str:
    """A text line must never open a fence, not even once its indent is gone:
    a stray opener would pair with a later fence and turn kept code live."""
    if _match_open(line.lstrip()) is not None:
        return "\\" + line.lstrip()
    return line


def _text_line(line: str) -> str:
    return _no_opener(_allowed_line(_denylist(line)))


def _prose(lines: list[str], keep_spans: bool) -> list[str]:
    """Text lines (no kept fence among them), neutralised as one text."""
    if not lines:
        return []
    slots: list[str] = []
    spans = paragraph_spans(lines) if keep_spans else [[] for _ in lines]
    protected = []
    for line, row in zip(lines, spans, strict=True):
        parts, pos = [], 0
        for s, e in row:
            parts += [line[pos:s], f"\x00{len(slots)}\x00"]
            slots.append(line[s:e])
            pos = e
        parts.append(line[pos:])
        protected.append("".join(parts))
    text = _neutralise("\n".join(protected))
    out = []
    for line in text.split("\n"):
        shaped = _allowed_line(line)
        restored = _SLOT_RE.sub(lambda m: slots[int(m.group(1))], shaped).replace("\x00", "")
        out.append(_no_opener(restored))
    return out


# --- the sanitizer ---------------------------------------------------------------------

_KEEP_SPANS, _KEEP_FENCES, _NO_CODE = "spans", "fences", "none"


def _sanitize(text: str, mode: str) -> str:
    out_lines: list[str] = []
    prose: list[str] = []
    fence: list[str] | None = None
    marker = ""
    for line in text.split("\n"):
        if fence is None:
            opened = _match_open(line) if mode != _NO_CODE else None
            if opened is None:
                prose.append(line)
                continue
            out_lines += _prose(prose, mode == _KEEP_SPANS)
            prose = []
            marker = opened[0]
            # kept at column 0: an indented opener under a list item would
            # open inside that item, and the item's end would end the fence
            fence = [_opener_line(marker, opened[1])]
        elif _closes(line, marker):
            out_lines += [*fence, marker]
            fence = None
        else:
            fence.append(line.rstrip())
    if fence is not None:  # unterminated fence: sanitized as text after all
        prose += fence
    out_lines += _prose(prose, mode == _KEEP_SPANS)
    return _EXCESS_NEWLINES_RE.sub("\n\n", "\n".join(out_lines)).strip()


def _cut(text: str, max_chars: int) -> str:
    cut = text[: max_chars - 1].rstrip() + "…"
    open_marker = _open_fence(cut)
    if open_marker is not None:  # the cut went through a kept fence: close it
        cut += "\n" + open_marker
    return cut


def sanitize_comment(text: str, *, max_chars: int = MAX_COMMENT_CHARS) -> str:
    src = normalize(str(text)[: max(max_chars, 1000) * MAX_INPUT_FACTOR])
    out = ""
    for mode in (_KEEP_SPANS, _KEEP_FENCES, _NO_CODE):
        out = _sanitize(src, mode)
        for _ in range(3):  # a cut can end inside a code span: re-sanitize the cut text
            if len(out) <= max_chars:
                break
            out = _sanitize(_cut(out, max_chars), mode)
        if len(out) > max_chars:
            out = _cut(out, max_chars)
        if not check(out):
            return out
    return out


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
    out = sanitize_comment(" ".join(normalize(str(text)).split()), max_chars=max_chars)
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

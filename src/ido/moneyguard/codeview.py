"""Code-only view of a source file: string literals and comments blanked.

Review round 3 of PR #41: a log line such as `log.warning("retry without
idempotency_key")` must not count as an idempotency key, and a string holding
`op.create_table("payments")` must not count as creating a table. `strip()`
returns text of the same length with the same line breaks, where the inside of
every string literal and every comment is replaced by spaces, so line numbers
and offsets still match the original.

`keep_keys=True` keeps a string literal whose whole content is one key-like
token (`"Idempotency-Key"`, `"receipt"`): that is a dict key or a header
name, not prose. A sentence that only mentions the word is still blanked.

The tokenizer is one linear regex pass (bounded triple-quoted strings, single
line quoted strings); it does not try to be a full lexer. Its mistakes only
ever matter in one direction per caller, and every caller is written so a
mistake keeps a finding rather than hides one.
"""

from __future__ import annotations

import re

# a string literal whose whole content is a key or header name
_KEY_LIKE = re.compile(r"[A-Za-z_][\w-]{0,63}")

_PY = re.compile(
    r'(?P<q3>"""|\'\'\')(?P<b3>[\s\S]{0,20000}?)(?P=q3)'
    r'|(?P<q>["\'])(?P<b>(?:\\.|(?!(?P=q))[^\\\n]){0,4096})(?P=q)'
    r"|(?P<c>#[^\n]{0,4096})"
)
_RB = re.compile(
    r'(?P<q>["\'])(?P<b>(?:\\.|(?!(?P=q))[^\\\n]){0,4096})(?P=q)|(?P<c>#[^\n]{0,4096})'
)
_JS = re.compile(
    r'(?P<q>["\'`])(?P<b>(?:\\.|(?!(?P=q))[^\\\n]){0,4096})(?P=q)'
    r"|(?P<c>//[^\n]{0,4096}|/\*[\s\S]{0,20000}?\*/)"
)
_PHP = re.compile(
    r'(?P<q>["\'])(?P<b>(?:\\.|(?!(?P=q))[^\\\n]){0,4096})(?P=q)'
    r"|(?P<c>//[^\n]{0,4096}|\#[^\n]{0,4096}|/\*[\s\S]{0,20000}?\*/)"
)
# SQL: only '...' is a string; "x" and `x` are identifiers (kept)
_SQL = re.compile(
    r"(?P<q>')(?P<b>(?:''|[^'\n]){0,4096})(?P=q)|(?P<c>--[^\n]{0,4096}|/\*[\s\S]{0,20000}?\*/)"
)

_BY_EXT = {
    "py": _PY,
    "pyi": _PY,
    "rb": _RB,
    "php": _PHP,
    "sql": _SQL,
}


def _lexer(path: str) -> re.Pattern[str]:
    ext = path.rsplit(".", 1)[-1].lower() if "." in path else ""
    return _BY_EXT.get(ext, _JS)


def _blank(text: str) -> str:
    return "".join("\n" if ch == "\n" else " " for ch in text)


def strip(text: str, path: str, *, keep_keys: bool = False, comments_only: bool = False) -> str:
    """`text` with string contents and comments replaced by spaces (same
    length, same newlines). Quotes stay, so `f("x")` still reads `f(" ")`.
    `comments_only=True` blanks the comments and keeps every string."""

    def repl(m: re.Match[str]) -> str:
        groups = m.groupdict()
        if groups.get("c") is not None:
            return _blank(m.group(0))
        if comments_only:
            return m.group(0)
        quote = groups.get("q3") or groups.get("q") or ""
        body = groups.get("b3") if groups.get("q3") else groups.get("b")
        body = body or ""
        if keep_keys and _KEY_LIKE.fullmatch(body):
            return m.group(0)
        return quote + _blank(body) + quote

    return _lexer(path).sub(repl, text)


def in_code(stripped: str, original: str, pos: int) -> bool:
    """True when the character at `pos` is code (not inside a string or a
    comment) in a text `strip()` produced from `original`."""
    return (
        0 <= pos < len(original) and stripped[pos] == original[pos] and not original[pos].isspace()
    )

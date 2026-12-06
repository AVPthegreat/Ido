"""Same cause, not just same line: compare the test's exception message
with the production one.

The crash-site binding (ido.prodfix.crashsite) shows the test's exception
came out of the production crash line. For a type the repository defines,
that is enough: the repository raises it on purpose. A builtin type is
different: one line can raise KeyError or TypeError for many reasons, and a
test can feed a made-up input (an int where a dict is expected) so the
production line raises the same type for another reason. For those the
messages must agree after normalising:

- KeyError: the key has the same type, and is the same key when it is a
  literal string or int;
- TypeError, AttributeError: the same quoted operand, attribute and type
  names, and the same text around them;
- ZeroDivisionError, IndexError: the same text with numbers masked.

Any other builtin type, a type from the standard library or a third-party
package (not defined in the repository), a missing production message, or
one longer than MAX_CAUSE_MESSAGE cannot be compared: a problem, so PR only.

The production message comes from the signed event and is untrusted: it is
only matched against fixed patterns, never evaluated (a key is parsed by a
small literal reader, not eval) and never used to build a pattern.
"""

from __future__ import annotations

import re
from pathlib import Path

from ido.proof.runners import RunRecord

# the runner keeps 300 characters of the test's message; a longer production
# message cannot be compared with it
MAX_CAUSE_MESSAGE = 300

_BUILTIN_MODULES = ("builtins.", "exceptions.")
_NAMES = frozenset({"TypeError", "AttributeError"})
_MASKED = frozenset({"ZeroDivisionError", "IndexError"})
# JavaScript has no modules for error types: these names are the runtime's
JS_BUILTIN_ERRORS = frozenset(
    {"TypeError", "RangeError", "ReferenceError", "SyntaxError", "URIError", "EvalError"}
)

_SPACE = re.compile(r"\s+")
_NUMBER = re.compile(r"\d+")
_QUOTED = re.compile(r"'([^'\\\n]*)'|\"([^\"\\\n]*)\"")
_INT = re.compile(r"[+-]?\d+")
_STR = re.compile(r"""'((?:[^'\\\n]|\\.)*)'|"((?:[^"\\\n]|\\.)*)\"""")
_FLOAT = re.compile(r"[+-]?(?:\d+\.\d*|\.\d+|\d+(?:\.\d*)?[eE][+-]?\d+)|nan|inf|-inf")
_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", "'": "'", '"': '"', "0": "\0"}


def _strip(message: str, short: str) -> str:
    """Whitespace collapsed, and a leading `Type: ` (some event sources add it) dropped."""
    text = _SPACE.sub(" ", message).strip()
    if text.startswith(short + ": "):
        text = text[len(short) + 2 :].strip()
    return text


def _unescape(body: str) -> str | None:
    out, i = [], 0
    while i < len(body):
        c = body[i]
        if c == "\\":
            nxt = body[i + 1 : i + 2]
            if nxt not in _ESCAPES:
                return None  # \x.., \u..: not worth reading, cannot compare
            out.append(_ESCAPES[nxt])
            i += 2
        else:
            out.append(c)
            i += 1
    return "".join(out)


def key_literal(text: str) -> tuple[str, object] | None:
    """(type name, value) of a KeyError's message (the key's repr), or None.

    Only str and int carry a value; bytes, float, tuple, None and bool are
    recognised by shape and carry their type only. Anything else (an
    object's repr) cannot be read."""
    if _INT.fullmatch(text):
        return "int", int(text)
    m = _STR.fullmatch(text)
    if m:
        value = _unescape(m.group(1) if m.group(1) is not None else m.group(2))
        return None if value is None else ("str", value)
    if text in ("True", "False"):
        return "bool", None
    if text == "None":
        return "NoneType", None
    if _FLOAT.fullmatch(text):
        return "float", None
    if len(text) > 1 and text[0] == "b" and _STR.fullmatch(text[1:]):
        return "bytes", None
    if text.startswith("(") and text.endswith(")"):
        return "tuple", None
    if text.startswith("frozenset("):
        return "frozenset", None
    return None


def _names(text: str) -> tuple[list[str], str]:
    """The quoted names, and the text with each one replaced by a placeholder."""
    names = [m.group(1) if m.group(1) is not None else m.group(2) for m in _QUOTED.finditer(text)]
    return names, _QUOTED.sub("'_'", text)


def _key_problem(prod: str, test: str) -> str:
    want, got = key_literal(prod), key_literal(test)
    if want is None:
        return "the production KeyError key cannot be read"
    if got is None:
        return "the test's KeyError key cannot be read"
    if want[0] != got[0]:
        return f"the test's KeyError key is a {got[0]}, the production key is a {want[0]}"
    if want[0] in ("str", "int") and want[1] != got[1]:
        return "the test's KeyError key is not the production key"
    return ""


def _names_problem(short: str, prod: str, test: str) -> str:
    want_names, want_text = _names(prod)
    got_names, got_text = _names(test)
    if want_names != got_names:
        return f"the test's {short} names other operands, attributes or types than production"
    if want_text != got_text:
        return f"the test's {short} message is not the production message"
    return ""


def _masked_problem(short: str, prod: str, test: str) -> str:
    if _NUMBER.sub("#", prod) != _NUMBER.sub("#", test):
        return f"the test's {short} message is not the production message (numbers masked)"
    return ""


def repo_defines(qualname: str, root: Path) -> bool:
    """The exception type's module is a repository module: its top-level
    package or module is in the repository copy (or its src/)."""
    top = qualname.split(".", 1)[0]
    if not top or not top.isidentifier() or "." not in qualname:
        return False
    for base in (root, root / "src"):
        if (base / top).is_dir() or (base / f"{top}.py").is_file():
            return True
    return False


def cause_problem(
    production_message: str | None, rec: RunRecord, root: Path, *, javascript: bool
) -> str:
    """'' when the test's exception has the production cause (see the module
    doc), or when its type is defined in the repository; else why not."""
    if javascript:
        short = rec.exc_type
        if short not in JS_BUILTIN_ERRORS:
            return ""  # JS has no type modules; never auto-merged, the label only
        kind = "masked"
    else:
        qual = rec.exc_qualname
        if not qual:
            return "the test's exception has no qualified type name"
        if not qual.startswith(_BUILTIN_MODULES):
            if repo_defines(qual, root):
                return ""  # the repository raises its own type on purpose
            return f"{qual} is not defined in the repository and its message cannot be compared"
        short = qual.split(".", 1)[1]
        if short == "KeyError":
            kind = "key"
        elif short in _NAMES:
            kind = "names"
        elif short in _MASKED:
            kind = "masked"
        else:
            return f"a {short} message cannot be compared with the production one"
    if production_message is None or not production_message.strip():
        return f"the production event has no {short} message to compare"
    if len(production_message) > MAX_CAUSE_MESSAGE:
        return f"the production {short} message is too long to compare"
    prod, test = _strip(production_message, short), _strip(rec.message, short)
    if kind == "key":
        return _key_problem(prod, test)
    if kind == "names":
        return _names_problem(short, prod, test)
    return _masked_problem(short, prod, test)

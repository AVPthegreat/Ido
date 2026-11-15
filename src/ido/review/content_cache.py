"""A small per-process cache of file contents at a commit.

A file at a full commit sha never changes, so its text can be reused by every
review of that commit in this worker: the surrounding-code window and the
repository context (review/repo_context.py) read the same diff files, and a
re-review of the same head (a forced `/ido review`, a retry) reads the same
callers again. Only full 40-hex (or 64-hex) shas are cached; a branch name or
a short sha is always fetched. A 404 is cached as "missing"; any other error
is not cached (it may be transient) and is raised to the caller.

Bounded by entry count and total characters, least recently used out first.
The cache is process-local memory only: nothing is written to disk.
"""

from __future__ import annotations

import re
import threading
from collections import OrderedDict
from typing import Any

_FULL_SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
MAX_ENTRIES = 512
MAX_CHARS = 16_000_000  # about 16 MB of text across all entries

_MISSING = object()
_lock = threading.Lock()
_Key = tuple[str, str, str, str]
_entries: OrderedDict[_Key, Any] = OrderedDict()
_chars = 0


def cacheable(ref: str) -> bool:
    return bool(_FULL_SHA_RE.match(ref or ""))


def clear() -> None:
    global _chars
    with _lock:
        _entries.clear()
        _chars = 0


def _get(key: _Key) -> Any:
    with _lock:
        if key not in _entries:
            return None
        _entries.move_to_end(key)
        return _entries[key]


def _put(key: _Key, value: Any) -> None:
    global _chars
    size = len(value) if isinstance(value, str) else 0
    if size > MAX_CHARS // 8:
        return  # one huge file must not flush everything else
    with _lock:
        old = _entries.pop(key, None)
        if isinstance(old, str):
            _chars -= len(old)
        _entries[key] = value
        _chars += size
        while _entries and (len(_entries) > MAX_ENTRIES or _chars > MAX_CHARS):
            _k, dropped = _entries.popitem(last=False)
            if isinstance(dropped, str):
                _chars -= len(dropped)


def scope_of(github: Any) -> str:
    """Which GitHub (API base URL) and which credentials (installation) a read
    went through: one installation's cached text is never served to another,
    and a GitHub Enterprise host never shares entries with github.com."""
    base = str(getattr(github, "base_url", "") or "")
    inst = getattr(github, "installation_id", None)
    return f"{base}|{inst if inst is not None else 'pat'}|{type(github).__name__}"


def peek(github: Any, repo_full_name: str, path: str, ref: str) -> tuple[bool, str | None]:
    """(in the cache, text or None for a cached 404) without any GitHub call."""
    if not cacheable(ref):
        return False, None
    hit = _get((scope_of(github), repo_full_name, ref, path))
    if hit is None:
        return False, None
    return True, (None if hit is _MISSING else hit)


def fetch_text(
    github: Any,
    repo_full_name: str,
    path: str,
    ref: str,
    *,
    fast_timeout: float | None = None,
) -> tuple[str | None, bool]:
    """(text or None when the file does not exist, served_from_cache).

    `fast_timeout` (repository context): one attempt with that HTTP timeout,
    no retry and no rate-limit sleep, through the client's
    `get_file_contents_fast` when it has one. Raises whatever the client
    raises for errors other than a 404."""
    key = (scope_of(github), repo_full_name, ref, path)
    use_cache = cacheable(ref)
    if use_cache:
        hit = _get(key)
        if hit is not None:
            return (None if hit is _MISSING else hit), True
    try:
        if fast_timeout is not None and hasattr(github, "get_file_contents_fast"):
            text = github.get_file_contents_fast(
                repo_full_name, path, ref=ref, timeout=fast_timeout
            )
        else:
            text = github.get_file_contents(repo_full_name, path, ref=ref)
    except Exception as exc:
        if getattr(exc, "status", None) == 404:
            if use_cache:
                _put(key, _MISSING)
            return None, False
        raise
    if not isinstance(text, str):
        return None, False
    if use_cache:
        _put(key, text)
    return text, False

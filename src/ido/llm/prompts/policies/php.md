### PHP
- Loose comparisons (`==`, `in_array` without strict, `switch`) with strings/numbers; `basename()`/`trim` that strips meaningful prefixes.
- Output: missing `htmlspecialchars`/escaping; a response sent without the right Content-Type is rendered as HTML (reflected XSS).
- `unserialize`, `include`/`require` with input, `extract`, path traversal via `../` in file names.
- Static/global state not reset after reload; relative paths resolved against the wrong directory.

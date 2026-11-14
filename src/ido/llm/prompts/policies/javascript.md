### JavaScript / Node.js
- Prototype pollution: writing `obj[key]` / merging / cloning with keys from input (`__proto__`, `constructor`, `prototype`); `for...in` copies inherited keys; `hasOwnProperty` taken from the object itself can be overridden; a strict `=== true` check loosened to truthy.
- Paths: `path.join`/`path.resolve`/`path.posix.join` with input does not stop `..`, absolute or drive-relative (`C:foo`) paths; a containment check must run on the final resolved path; `require()`/`import()` of a name from input loads arbitrary files.
- HTML: escaping a URL is not enough inside `href`/`src` (`javascript:` URLs); a string concatenated into HTML or a redirect body needs the right encoder for its context.
- Options: a destructured option (`{ tls, ...rest }`) dropped from what is forwarded silently disables it (TLS verification, timeouts, limits); spreading user objects over defaults overrides them.
- Streams and events: a stream or emitter with no `'error'` listener crashes the process; piped/unpiped streams must be resumed or destroyed on every path; callbacks called twice or never.
- Async: missing `await` (a promise treated as a value, errors lost), `async` callbacks in `forEach`, work started again while a previous async run is still finishing.
- Coercion: `==`, `parseInt` without radix, `typeof null === 'object'`, `NaN` comparisons, `Number('')` is 0, `String(undefined)`; returning `{}` versus `{ key: undefined }` changes what a later merge keeps.
- Regex: user input into `new RegExp` unescaped; overlapping quantifiers (ReDoS); a NUL or newline that a regex or split no longer strips.

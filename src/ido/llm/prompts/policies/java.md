### Java / Kotlin
- Validation must also run in deserialization paths (`readResolve`, `readObject`, Jackson creators), not only in the constructor.
- Unbounded caches/maps keyed by user input (memory DoS); `ConcurrentHashMap` check-then-act races.
- Path checks on `Path` elements (`..` anywhere vs after normalization); `File` vs canonical path comparisons.
- Script engines, expression languages and template engines: removed class whitelists/sandboxes expose arbitrary classes.
- Protocol/host validation skipped for one request shape (e.g. missing authority or host header).
- `equals` vs `==` on boxed/strings, integer overflow, unclosed streams (no try-with-resources), swallowed `Throwable`/`Error`.

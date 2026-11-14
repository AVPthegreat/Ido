### Go
- A slice or buffer reused across iterations while an earlier `Send`/`Write`/goroutine may still hold it (aliasing); `append` sharing a backing array.
- Locks: a lock released before the data it guards is copied; a mutex copied by value; `defer` inside a loop.
- Authorization: a request field normalized or defaulted AFTER the permission check (or the check sees a different value than the handler uses).
- Input bounds: counts of tags/items/headers parsed with no cap (CPU or memory amplification); `io.ReadAll` on unbounded bodies.
- Errors ignored (`_ =`), nil maps written, nil pointer on an error path, a wrapped iterator/interface method not overridden so the embedded one bypasses a limit.
- Logging or returning structs that embed credentials.

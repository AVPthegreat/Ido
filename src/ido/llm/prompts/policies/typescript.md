### TypeScript
- Everything in the JavaScript list applies (types vanish at runtime: input is still `unknown`).
- `as` casts and non-null `!` hide real undefined/null; a type guard that checks arrays only misses tuples/readonly arrays (or the reverse).
- Config/option merging: a top-level option no longer copied into a derived/per-environment config is silently ignored.

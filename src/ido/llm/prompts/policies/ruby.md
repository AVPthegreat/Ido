### Ruby
- Sandboxes/allowlists of callable methods (`inspect`, `send`, `public_send`, `instance_variable_get`) widened: each added method is reachable by untrusted templates.
- `send`/`constantize`/`eval` with input; `YAML.load` (unsafe) vs `safe_load`; `File.join` with input.
- Regex `^`/`$` match per line (use `\A`/`\z` for validation).
- Keyword splats/blocks skipped by argument handling; `nil` vs `false` vs empty.

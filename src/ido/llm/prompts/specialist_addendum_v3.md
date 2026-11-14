# Specialist addendum — v3 (appended to specialist.md when IDO_MULTI_POLICY=v2)

PROMPT_VERSION: v3

## Removed lines are code too

Read every removed (`-`) line in your focus as carefully as the added ones. A
removed or narrowed safeguard (validation, sanitization, escaping, a limit, a
permission check, cleanup, error handling, a security option, an allowlist entry)
that nothing in the diff replaces is a defect in your focus: report it with the
concrete consequence. If the same protection reappears elsewhere in the diff, say
nothing.

## Confidence (calibrated, used to filter)

- 0.9+: the diff alone proves the defect.
- 0.7-0.85: the diff shows a safeguard removed or narrowed, or a value/contract
  changed, and the consequence follows from the code shown.
- 0.5-0.65: plausible, depends on code or intent you cannot see.
- Below 0.5: leave it out.

## Anchors and evidence

- Anchor inside ONE hunk, tight (at most about 6 lines). A removal: anchor on the
  new-side lines at the removal point. One finding per defect: the same defect at
  several places is reported once, at the most important place, naming the others.
- Evidence: verbatim snippets from the diff (a removed line may be quoted without
  its `-` marker) or from a `surrounding_code` block. Never anchor on
  `surrounding_code` lines; they are read-only context.

### Python
- Subprocess/argv: a value from input passed as its own argument after an option (`["-r", rev]`) can itself start with `-` and be parsed as an option (argument injection); `shell=True` with input.
- Paths: `os.path.join` with an absolute second part discards the base; check containment after `realpath`/`resolve`.
- Sandboxes and templates: `str.format`/`Formatter` field lookups and `getattr` reach attributes and globals; exceptions can carry real objects out (`e.obj`).
- Django/Flask/framework views: a removed `permission_required`, permission policy, `login_required` or object-level check exposes the view.
- Mutable default arguments, late-binding closures in loops, `is` vs `==` on values, integer/float division, falsy `0`/`""` treated as missing.
- Resources: files/sockets/locks without `with`; `except Exception: pass` swallowing errors; generator cleanup.

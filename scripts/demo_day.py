"""Demo day, offline: the four demo PRs end to end (same as `ido demo-day`).

    timeout 120 uv run python scripts/demo_day.py            # all four
    timeout 120 uv run python scripts/demo_day.py --only a   # just the proven bug
    timeout 120 uv run python scripts/demo_day.py --check    # compare with expected/

Canned model answers, recording fake GitHub; no network, no key, no cost.
`--live` runs nothing: see docs/DEMO_DAY_RUNBOOK.md.
"""

from __future__ import annotations

import sys

from ido.demo.demo_day import main

if __name__ == "__main__":
    sys.exit(main())

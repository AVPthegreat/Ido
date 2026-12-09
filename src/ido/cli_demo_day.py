"""`ido demo-day`: the four demo-day PRs end to end, offline (ido.demo.demo_day).

ido demo-day                 # a, b, c, d: canned model, fake GitHub, real pipeline
ido demo-day --only a,d      # a subset
ido demo-day --check         # exit 1 if the output differs from examples/demo-day/expected
ido demo-day --live          # documentation only: see docs/DEMO_DAY_RUNBOOK.md
"""

from __future__ import annotations

import argparse
from typing import Any


def register(sub: Any) -> None:
    from ido.demo.demo_day import add_arguments

    p = sub.add_parser(
        "demo-day",
        help="Offline demo-day run: proven bug, money guard, clean PR, production fix",
    )
    add_arguments(p)


def dispatch(args: argparse.Namespace) -> bool:
    if args.command != "demo-day":
        return False
    from ido.demo.demo_day import run_cli

    status = run_cli(args)
    if status:
        raise SystemExit(status)
    return True

"""pytest plugin Ido loads inside the proof sandbox (-p ido_proof_pytest_plugin).

Writes one JSON line per test phase to $IDO_PROOF_RESULT: the test id, the
phase, the outcome and the exception type, so Ido can tell an assertion that
reproduces the bug from an import error or a syntax error.
"""

from __future__ import annotations

import json
import os

import pytest

_OUT = os.environ.get("IDO_PROOF_RESULT", "")


def _emit(record: dict) -> None:
    if not _OUT:
        return
    with open(_OUT, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(record) + "\n")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):  # noqa: ANN001, ANN201 - pytest hook signature
    outcome = yield
    report = outcome.get_result()
    if report.when != "call" and not report.failed:
        return
    exc = call.excinfo
    _emit(
        {
            "test": report.nodeid,
            "phase": report.when,
            "outcome": report.outcome,
            "exc_type": exc.typename if exc is not None else "",
            "message": str(exc.value)[:300] if exc is not None else "",
        }
    )


def pytest_collectreport(report):  # noqa: ANN001, ANN201 - pytest hook signature
    if report.failed:
        _emit(
            {
                "test": report.nodeid,
                "phase": "collect",
                "outcome": "failed",
                "exc_type": "CollectionError",
                "message": str(report.longrepr)[-300:],
            }
        )

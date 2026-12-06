"""Ido's pytest wrapper for proof runs (lives OUTSIDE the PR's tree).

    python -I -B ido_proof_pytest_run.py --path <repo> [--path <repo>/src] -- <pytest args>

Why a wrapper instead of `python -m pytest`:

- `-I` (isolated mode): no PYTHON* variables, no user site, and neither the
  current directory nor this script's directory is put on sys.path. So a
  PR's `sitecustomize.py`, `usercustomize.py`, `*.pth`, `pytest.py` or a
  file shadowing a stdlib module (`json.py`) is never imported by accident;
- pytest is imported BEFORE the repository is on sys.path, and the
  repository is APPENDED after the standard library and site-packages
  (with `--import-mode=append` pytest does the same for the test's dir);
- the caller adds `--noconftest -c /dev/null -p no:cacheprovider`, so the
  PR's conftest.py files and pytest.ini / pyproject / setup.cfg / tox.ini
  settings (addopts, plugins) do not apply;
- one JSON line per test phase goes to an Ido-owned result descriptor
  (IDO_PROOF_RESULT_FD, or IDO_PROOF_RESULT_PATH in the docker backend),
  not to a file in the scratch dir, followed by a final {"exit": code}.
"""

from __future__ import annotations

import json
import os
import sys

import pytest  # before the repository is on sys.path: a PR's pytest.py cannot shadow it


def _result_stream():  # noqa: ANN202 - a text stream or None
    fd = os.environ.pop("IDO_PROOF_RESULT_FD", "")
    path = os.environ.pop("IDO_PROOF_RESULT_PATH", "")
    if fd.isdigit():
        os.set_inheritable(int(fd), False)  # not for the test's subprocesses
        return os.fdopen(int(fd), "a", encoding="utf-8", buffering=1)
    if path:
        return open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
    return None


_OUT = _result_stream()


def _emit(record: dict) -> None:
    if _OUT is not None:
        _OUT.write(json.dumps(record) + "\n")
        _OUT.flush()


def _frames(excinfo) -> list[str]:  # noqa: ANN001 - pytest ExceptionInfo
    out: list[str] = []
    try:
        for entry in excinfo.traceback:
            out.append(str(entry.path))
    except Exception:  # noqa: BLE001 - frames are a bonus, never fatal
        pass
    return out[-30:]


class IdoProofPlugin:
    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_makereport(self, item, call):  # noqa: ANN001, ANN201 - pytest hook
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
                "frames": _frames(exc) if exc is not None else [],
            }
        )

    def pytest_collectreport(self, report) -> None:  # noqa: ANN001 - pytest hook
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


def main(argv: list[str]) -> int:
    paths: list[str] = []
    rest = list(argv)
    while rest and rest[0] == "--path" and len(rest) >= 2:
        paths.append(rest[1])
        rest = rest[2:]
    if rest[:1] == ["--"]:
        rest = rest[1:]
    for p in paths:  # AFTER the stdlib and site-packages, never before
        if p not in sys.path:
            sys.path.append(p)
    code = int(pytest.main(rest, plugins=[IdoProofPlugin()]))
    _emit({"exit": code})
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

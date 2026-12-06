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
  not to a file in the scratch dir, followed by a final {"exit": code};
- every line carries the run's random nonce (IDO_PROOF_NONCE_FD /
  IDO_PROOF_NONCE_PATH), read and closed / deleted before the test is
  imported; the writer is a closure inside main(), not a module global.
  The test still runs in THIS process, so a hostile test can find the nonce
  in memory: see docs/proof.md, "Residual risk".
"""

from __future__ import annotations

import json
import os
import sys

import pytest  # before the repository is on sys.path: a PR's pytest.py cannot shadow it


def _open_channel() -> tuple[object | None, str]:
    """(result stream, nonce), each env variable consumed exactly once.

    The result descriptor is made close-on-exec (no subprocess of the test
    inherits it); the nonce pipe is read to the end and closed, the docker
    nonce file deleted, all BEFORE pytest imports the test."""
    fd = os.environ.pop("IDO_PROOF_RESULT_FD", "")
    path = os.environ.pop("IDO_PROOF_RESULT_PATH", "")
    nonce_fd = os.environ.pop("IDO_PROOF_NONCE_FD", "")
    nonce_path = os.environ.pop("IDO_PROOF_NONCE_PATH", "")
    nonce = ""
    if nonce_fd.isdigit():
        chunks = []
        while chunk := os.read(int(nonce_fd), 256):
            chunks.append(chunk)
        os.close(int(nonce_fd))
        nonce = b"".join(chunks).decode("ascii", errors="replace").strip()
    elif nonce_path:
        with open(nonce_path, encoding="ascii", errors="replace") as fh:
            nonce = fh.read().strip()
        os.unlink(nonce_path)
    stream = None
    if fd.isdigit():
        os.set_inheritable(int(fd), False)  # O_CLOEXEC: not for the test's subprocesses
        stream = os.fdopen(int(fd), "a", encoding="utf-8", buffering=1)
    elif path:
        stream = open(path, "a", encoding="utf-8", buffering=1)  # noqa: SIM115
    return stream, nonce


def _frames(excinfo) -> list[str]:  # noqa: ANN001 - pytest ExceptionInfo
    out: list[str] = []
    try:
        for entry in excinfo.traceback:
            out.append(str(entry.path))
    except Exception:  # noqa: BLE001 - frames are a bonus, never fatal
        pass
    return out[-30:]


def _stack(excinfo) -> list[dict]:  # noqa: ANN001 - pytest ExceptionInfo
    """The stack with 1-based lines and function names, innermost first."""
    out: list[dict] = []
    try:
        for entry in excinfo.traceback:
            out.append(
                {
                    "file": str(entry.path),
                    "line": int(entry.lineno) + 1,
                    "function": str(entry.name),
                }
            )
    except Exception:  # noqa: BLE001 - frames are a bonus, never fatal
        pass
    return list(reversed(out[-30:]))


def _qualname(tp: type) -> str:
    try:
        return f"{tp.__module__}.{tp.__qualname__}"[:200]
    except Exception:  # noqa: BLE001 - a hostile metaclass: no qualified name
        return ""


def main(argv: list[str]) -> int:
    paths: list[str] = []
    rest = list(argv)
    while rest and rest[0] == "--path" and len(rest) >= 2:
        paths.append(rest[1])
        rest = rest[2:]
    if rest[:1] == ["--"]:
        rest = rest[1:]

    # the channel lives only in this closure: no module global for the test
    # to call (`__main__._emit` used to be one)
    stream, nonce = _open_channel()

    def emit(record: dict) -> None:
        if stream is not None:
            stream.write(json.dumps({**record, "nonce": nonce}) + "\n")  # type: ignore[attr-defined]
            stream.flush()  # type: ignore[attr-defined]

    class IdoProofPlugin:
        @pytest.hookimpl(hookwrapper=True)
        def pytest_runtest_makereport(self, item, call):  # noqa: ANN001, ANN201 - pytest hook
            outcome = yield
            report = outcome.get_result()
            # call reports, plus failed or SKIPPED setup / teardown (a skip in
            # a fixture must be visible: "passed" means no skips at all)
            if report.when != "call" and not (report.failed or report.skipped):
                return
            exc = call.excinfo
            emit(
                {
                    "test": report.nodeid,
                    "phase": report.when,
                    "outcome": report.outcome,
                    "exc_type": exc.typename if exc is not None else "",
                    # the exact type, module included (prodfix compares it
                    # with the production error's qualified type)
                    "exc_qualname": _qualname(exc.type) if exc is not None else "",
                    "message": str(exc.value)[:300] if exc is not None else "",
                    "frames": _frames(exc) if exc is not None else [],
                    "stack": _stack(exc) if exc is not None else [],
                    # xfail (outcome skipped) and xpass (outcome passed)
                    "xfail": hasattr(report, "wasxfail"),
                }
            )

        def pytest_collectreport(self, report) -> None:  # noqa: ANN001 - pytest hook
            if report.failed:
                emit(
                    {
                        "test": report.nodeid,
                        "phase": "collect",
                        "outcome": "failed",
                        "exc_type": "CollectionError",
                        "message": str(report.longrepr)[-300:],
                    }
                )

    for p in paths:  # AFTER the stdlib and site-packages, never before
        if p not in sys.path:
            sys.path.append(p)
    code = int(pytest.main(rest, plugins=[IdoProofPlugin()]))
    emit({"exit": code})
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

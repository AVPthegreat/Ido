"""Run an external analyser safely: hard timeout, clean env, whole-tree kill.

- The child gets a minimal environment (PATH, a private HOME, locale and the
  tool's own switches). Ido's secrets (IDO_LLM_API_KEY, webhook secret, App
  key path) are never inherited by third-party tools.
- The child runs in its own process group, so a timeout kills Semgrep's
  semgrep-core / CodeQL's JVM children too, not just the wrapper.
"""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path

_PASSTHROUGH = ("PATH", "LANG", "LC_ALL", "TMPDIR", "SSL_CERT_FILE", "SSL_CERT_DIR")


class ToolTimeout(Exception):
    pass


class ToolMissing(Exception):
    pass


@dataclass
class ProcResult:
    returncode: int
    stdout: str
    stderr: str


def clean_env(home: Path, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {k: os.environ[k] for k in _PASSTHROUGH if k in os.environ}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env["HOME"] = str(home)
    env.update(extra or {})
    return env


def run_tool(
    argv: list[str],
    *,
    timeout: float,
    cwd: Path,
    env: dict[str, str],
) -> ProcResult:
    """Run argv; raise ToolMissing / ToolTimeout. Never uses a shell."""
    try:
        proc = subprocess.Popen(  # noqa: S603 - argv list, no shell
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
    except FileNotFoundError as exc:
        raise ToolMissing(argv[0]) from exc
    except PermissionError as exc:
        raise ToolMissing(f"{argv[0]} (not executable)") from exc
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        with contextlib.suppress(ProcessLookupError):
            os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise ToolTimeout(f"{Path(argv[0]).name} exceeded {timeout:.0f}s") from exc
    return ProcResult(proc.returncode, out, err)


def short_error(text: str, limit: int = 300) -> str:
    """Last meaningful stderr line(s), trimmed: operator-facing, no dumps."""
    lines = [ln.strip() for ln in text.strip().splitlines() if ln.strip()]
    return " | ".join(lines[-2:])[:limit]

"""Red team (docs/BREAK_REPORT.md): escape attempts against the real local jail.

Each attack is a Python program a hostile proof test could run. All of them
must fail inside the jail, and nothing may outlive the run. Skipped where the
jail cannot be set up (the proof stage then refuses to run at all).
"""

from __future__ import annotations

import os
import sys
import textwrap
import time
from pathlib import Path

import pytest

from ido.proof.sandbox import SandboxLimits, jail_probe, run_jail

JAIL_PROBLEM = jail_probe(True)
pytestmark = pytest.mark.skipif(bool(JAIL_PROBLEM), reason=f"jail unavailable: {JAIL_PROBLEM}")


def _run(tmp_path: Path, code: str, *, timeout: float = 5.0, **limits):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "probe.py").write_text(textwrap.dedent(code), encoding="utf-8")
    return run_jail(
        [sys.executable, "-u", "probe.py"],
        cwd=repo,
        ro=[repo, Path(sys.prefix), Path(sys.base_prefix)],
        scratch=tmp_path / "scratch",
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "scratch")},
        limits=SandboxLimits(timeout_s=timeout, **limits),
    )


DENIED = {
    "read_pid1_environ": "open('/proc/1/environ', 'rb').read()",
    "read_worker_environ": "import os; open(f'/proc/{os.getppid()}/environ', 'rb').read()",
    "read_worker_memory": "import os; open(f'/proc/{os.getppid()}/mem', 'rb')",
    "read_etc_passwd": "open('/etc/passwd').read()",
    "list_home": "import os; os.listdir('/home')",
    "symlink_to_host_file": (
        "import os; p = os.environ['HOME'] + '/s'; os.symlink('/etc/passwd', p); open(p).read()"
    ),
    "hardlink_host_file_into_scratch": (
        "import os; os.link('/etc/ld.so.cache', os.environ['HOME'] + '/l')"
    ),
    "write_outside_scratch": "open('{outside}/pwned', 'w').write('x')",
    "fifo_outside_scratch": "import os; os.mkfifo('{outside}/fifo')",
    "write_dev_shm": "open('/dev/shm/ido-break-probe', 'w').write('x')",
    "rename_in_readonly_repo": "import os; os.rename('probe.py', 'x.py')",
    "tcp_connect": (
        "import socket; s = socket.socket(); s.settimeout(1); s.connect(('1.1.1.1', 80))"
    ),
    "udp_send": (
        "import socket; s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); "
        "s.sendto(b'x', ('1.1.1.1', 53))"
    ),
    "unix_socket_docker": (
        "import socket; s = socket.socket(socket.AF_UNIX); s.connect('/var/run/docker.sock')"
    ),
}


@pytest.mark.parametrize("name", sorted(DENIED))
def test_escape_attempt_fails(tmp_path: Path, name: str) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    res = _run(tmp_path, DENIED[name].replace("{outside}", str(outside)))
    assert res.returncode not in (0, None), (name, res.output[-300:])
    assert "Error" in res.output  # PermissionError / OSError, not a jail set-up failure
    assert list(outside.iterdir()) == []
    assert not Path("/dev/shm/ido-break-probe").exists()


def test_an_orphan_does_not_outlive_the_run(tmp_path: Path) -> None:
    outside = tmp_path / "scratch"
    res = _run(
        tmp_path,
        """
        import os, time
        if os.fork() == 0:
            time.sleep(1.5)
            open(os.environ['HOME'] + '/orphan-was-here', 'w').write('x')
        else:
            print('parent done')
        """,
    )
    assert res.returncode == 0
    time.sleep(2.5)
    assert not (outside / "orphan-was-here").exists()


def test_sleeping_past_the_budget_is_killed(tmp_path: Path) -> None:
    start = time.monotonic()
    res = _run(
        tmp_path,
        "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)",
        timeout=1.5,
    )
    assert res.timed_out and res.returncode is None
    assert time.monotonic() - start < 10


def test_fork_bomb_stops_at_the_process_margin(tmp_path: Path) -> None:
    res = _run(
        tmp_path,
        """
        import os, time
        n = 0
        try:
            while True:
                if os.fork() == 0:
                    time.sleep(30)
                    os._exit(0)
                n += 1
        except OSError:
            print('stopped at', n)
        """,
    )
    assert "stopped at" in res.output
    n = int(res.output.split("stopped at")[1].split()[0])
    assert n <= 16


def test_huge_output_is_capped(tmp_path: Path) -> None:
    res = _run(tmp_path, "import sys\nfor _ in range(200000): sys.stdout.write('A' * 100 + '\\n')")
    assert len(res.output) < 70_000


def test_filling_the_disk_is_stopped(tmp_path: Path) -> None:
    res = _run(
        tmp_path,
        """
        import os
        for i in range(100):
            open(os.environ['HOME'] + f'/f{i}', 'wb').write(b'x' * (8 * 1024 * 1024 - 1))
        """,
    )
    assert res.quota_exceeded and res.returncode is None


def test_secrets_in_the_worker_env_are_not_inherited(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("IDO_LLM_API_KEY", "sk-red-team-secret")
    res = _run(tmp_path, "import os; print(sorted(os.environ))")
    assert "IDO_LLM_API_KEY" not in res.output and "sk-red-team" not in res.output
    assert os.environ["IDO_LLM_API_KEY"] == "sk-red-team-secret"

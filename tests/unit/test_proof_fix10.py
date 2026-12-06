"""Regression tests for proof fix 10: Node in the jail on GitHub's runner.

The runner's image ships Node 24, whose V8 reserves more than 1 GiB of address
space at start-up (a 512 MB code range on top of its heap cage), and the
runner's `ulimit -s` is 16 MB, which glibc reserves per thread. Under the
jail's RLIMIT_AS (IDO_PROOF_MEMORY_MB, 1024) V8 stopped with SIGTRAP (-5)
before any test ran, reported as "the test runner exited -5". The seccomp
filter was not involved.

Fixes: the jail caps RLIMIT_STACK at 8 MB on every host; a V8 out-of-memory
at start-up is a clear `error` naming IDO_PROOF_MEMORY_MB; CI pins Node 22.23.
"""

from __future__ import annotations

import resource
import shutil
import sys
import textwrap
from pathlib import Path

import pytest

from ido.proof._jail import DEFAULT_STACK_BYTES
from ido.proof.runners import install_support
from ido.proof.sandbox import SandboxLimits, jail_probe, run_jail
from ido.proof.snapshot import make_read_only
from ido.proof.stage import ProofConfig, _v8_out_of_memory, run_test

JAIL_PROBLEM = jail_probe(True)
requires_jail = pytest.mark.skipif(bool(JAIL_PROBLEM), reason=f"jail unavailable: {JAIL_PROBLEM}")
requires_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "proof"

# what Node 24 printed on the runner (run 47655044163), trimmed
NODE24_RUNNER_OUTPUT = """

#
# Fatal process out of memory: Failed to reserve virtual memory for CodeRange
#
----- Native stack trace -----

 1: 0x9f17a1  [/usr/local/bin/node]
 2: 0x27e8885 v8::base::FatalOOM(v8::base::OOMType, char const*) [/usr/local/bin/node]
"""


def test_v8_out_of_memory_reads_v8s_reason() -> None:
    assert (
        _v8_out_of_memory(NODE24_RUNNER_OUTPUT) == "Failed to reserve virtual memory for CodeRange"
    )
    assert (
        _v8_out_of_memory("# Fatal process out of memory: SegmentedTable::InitializeTable (x)")
        == "SegmentedTable::InitializeTable (x)"
    )
    assert _v8_out_of_memory("# Fatal process out of memory:") == "V8 fatal out of memory"
    assert len(_v8_out_of_memory("# Fatal process out of memory: " + "x" * 500)) == 120


@pytest.mark.parametrize(
    "output",
    ["", "Error [ERR_MODULE_NOT_FOUND]: Cannot find module", "RangeError: out of memory-ish"],
)
def test_v8_out_of_memory_ignores_other_output(output: str) -> None:
    assert _v8_out_of_memory(output) == ""


@requires_jail
def test_jail_caps_the_stack_whatever_the_host_ulimit(tmp_path: Path) -> None:
    soft, hard = resource.getrlimit(resource.RLIMIT_STACK)
    wanted = 16 << 20  # the GitHub runner's `ulimit -s`
    if hard != resource.RLIM_INFINITY and hard < wanted:
        pytest.skip(f"hard RLIMIT_STACK {hard} is below 16 MB here")
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "probe.py").write_text(
        textwrap.dedent(
            """
            import resource
            print("STACK", resource.getrlimit(resource.RLIMIT_STACK))
            """
        ),
        encoding="utf-8",
    )
    resource.setrlimit(resource.RLIMIT_STACK, (wanted, hard))
    try:
        res = run_jail(
            [sys.executable, "-u", "probe.py"],
            cwd=repo,
            ro=[repo, Path(sys.prefix), Path(sys.base_prefix)],
            scratch=tmp_path / "scratch",
            env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "scratch")},
            limits=SandboxLimits(timeout_s=20),
        )
    finally:
        resource.setrlimit(resource.RLIMIT_STACK, (soft, hard))
    assert DEFAULT_STACK_BYTES == 8 << 20
    assert f"STACK ({DEFAULT_STACK_BYTES}, {DEFAULT_STACK_BYTES})" in res.output, res.output


@requires_jail
@requires_node
def test_node_out_of_address_space_is_a_clear_error_not_a_proof(tmp_path: Path) -> None:
    # 256 MB is below what any Node 22+ reserves at start-up: the same failure
    # the runner's Node 24 hit at 1024 MB
    work = tmp_path / "w"
    repo = work / "repo"
    shutil.copytree(FIXTURES / "js_cart" / "head", repo)
    (repo / "t.test.mjs").write_text(
        "import test from 'node:test';\nimport assert from 'node:assert';\n"
        "test('x', () => { assert.equal(1, 2); });\n",
        encoding="utf-8",
    )
    install_support(work / "support")
    make_read_only(repo)
    verdict, res = run_test(
        ProofConfig(timeout_s=30, memory_mb=256),
        workdir=work,
        repo=repo,
        support=work / "support",
        language="javascript",
        filename="t.test.mjs",
        expected_exception="AssertionError",
    )
    assert res.returncode == -5, res.output  # V8's deliberate SIGTRAP
    assert verdict.status == "error"
    assert verdict.reason.startswith("node ran out of address space ("), verdict.reason
    assert "IDO_PROOF_MEMORY_MB=256: no test ran" in verdict.reason

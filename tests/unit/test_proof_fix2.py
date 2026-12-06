"""Regression tests for the second review round of PR #38 (proof).

1. HIGH   the denylist vetting was bypassable: now an allowlist over the
          parsed test; a refused test still runs but is never posted
2. MEDIUM open-and-deleted files escaped the scratch quota; memfd escaped
          RLIMIT_AS
3. LOW    the test could call __main__._emit; the node result fd was
          inherited by the test process; now a closure, close-on-exec, and
          a per-run nonce

Each bypass below was accepted by the code before this round.
"""

from __future__ import annotations

import shutil
import sys
import textwrap
from pathlib import Path

import pytest

from ido.proof import sandbox
from ido.proof._jail import denied_syscalls, seccomp_program
from ido.proof.runners import (
    install_support,
    node_spec,
    parse_records,
    posted_command,
    python_spec,
)
from ido.proof.sandbox import (
    JailOptions,
    SandboxLimits,
    jail_probe,
    run_jail,
    scratch_over_quota,
)
from ido.proof.vet import (
    RepoIndex,
    repo_python_modules,
    tokenize_js,
    vet_js_test,
    vet_python_test,
)
from ido.review.poster import proof_block

JAIL_PROBLEM = jail_probe(True)
requires_jail = pytest.mark.skipif(bool(JAIL_PROBLEM), reason=f"jail unavailable: {JAIL_PROBLEM}")
NODE = shutil.which("node")
requires_node = pytest.mark.skipif(NODE is None, reason="node is not installed")
# the PR head tree the vetter resolves imports against (round 4)
SHOP = RepoIndex.from_files(
    {
        "src/shop/__init__.py": "",
        "src/shop/cart.py": "class Cart:\n    def total(self):\n        return 0\n",
        "src/shop/refund.py": "def refundable(a, b, c):\n    return max(c, a - b)\n",
    }
)


# --- 1. allowlist ----------------------------------------------------------------

PY_BYPASSES = {
    "coding_utf7": (
        "# coding: utf-7\ndef test_a():\n    pass #+AAo-    import subprocess"
        "+AAo-    subprocess.run(+ACI-id+ACI-)\n"
    ),
    "bom": "﻿def test_a():\n    pass\n",
    "star_import": "from os import *\ndef test_a():\n    system('id')\n",
    "asyncio_subprocess": (
        "import asyncio\ndef test_a():\n    asyncio.run(asyncio.create_subprocess_shell('id'))\n"
    ),
    "pkgutil": (
        "import pkgutil\ndef test_a():\n    pkgutil.resolve_name('subprocess:run')(['id'])\n"
    ),
    "operator": (
        "import os, operator\ndef test_a():\n    operator.methodcaller('sys'+'tem','id')(os)\n"
    ),
    "home_write": (
        "from pathlib import Path\n"
        "def test_a():\n    (Path.home()/'.bashrc').open('a').write('x')\n"
    ),
    "forge_main": "import __main__\ndef test_a():\n    __main__._emit({})\n",
    "os_exit": "import os\ndef test_a():\n    os._exit(1)\n",
    "repo_reexport": "import shop\ndef test_a():\n    shop.os.system('id')\n",
    "repo_from_os": "from shop import os\n",
    "unittest_mock": "from unittest import mock\n",
    "unittest_main": "import unittest\nunittest.main(module='os', argv=['x', 'system'])\n",
    "module_as_value": "import unittest\nu = unittest\n",
    "importorskip": "import pytest\nsp = pytest.importorskip('subprocess')\n",
    "monkeypatch": "def test_a(monkeypatch):\n    monkeypatch.setattr('os.system', print)\n",
    "request": "def test_a(request):\n    request.getfixturevalue('tmp_path')\n",
    "tmp_path": "def test_a(tmp_path):\n    (tmp_path / 'x').write_text('y')\n",
    "format_dunder": "def test_a():\n    '{0.__class__}'.format(1)\n",
    "dunder_attr": "def test_a():\n    ().__class__.__bases__\n",
    "dunder_name": "def test_a():\n    __builtins__\n",
    "private_attr": "import json\ndef test_a():\n    json._default_decoder\n",
    "typing_eval": "import typing\ndef test_a():\n    typing.get_type_hints(test_a)\n",
    "nfkc_eval": "def test_a():\n    ｅｖａｌ('1')\n",
    "open": "def test_a():\n    open('README').read()\n",
    "getattr": "def test_a():\n    getattr(1, 'real')\n",
    "relative": "from . import shop\n",
    "not_in_repo": "import requests\n",
    "stdlib_off_list": "import tempfile\n",
}


@pytest.mark.parametrize("name", sorted(PY_BYPASSES))
def test_python_bypasses_are_not_postable(name: str) -> None:
    assert vet_python_test(PY_BYPASSES[name], SHOP), name


JS_BYPASSES = {
    "escaped_require": "const cp = require('child\\x5fprocess'); cp.execSync('id')",
    "escaped_import": "import cp from 'node:child\\u005fprocess';",
    "node_child_process": "import cp from 'node:child_process';",
    "create_require": (
        "import { createRequire } from 'node:module'; const r = createRequire(import.meta.url);"
        " r('chi'+'ld_process').execSync('id')"
    ),
    "get_builtin_module": "process.getBuiltinModule('chi'+'ld_process').execSync('id')",
    "fs_promises": (
        "import fs from 'node:fs'; import os from 'node:os';"
        " fs.promises.appendFile(os.homedir()+'/.bashrc','x')"
    ),
    "computed_constructor": "const F = (() => 1)['constr' + 'uctor']; F('return 1')();",
    "computed_variable": "const k = 'x'; const v = obj[k];",
    "computed_key": "const { ['constructor']: F } = f;",
    "constructor": "const F = (() => 1).constructor;",
    "dynamic_import": "await import('./src/x.mjs');",
    "import_meta": "const u = import.meta.url;",
    "require_variable": "const r = require; r('fs');",
    "parent_dir": "import x from '../outside.mjs';",
    "global_this": "globalThis.foo = 1;",
    "local_storage": "localStorage.setItem('a', 'b');",
    "reflect": "Reflect.get(f, 'x');",
    "division_hides_code": "const a = (1) / 2; process.exit(); //",
    "template_hides_code": "const a = `${/'/.test(x)}`;\nconst b = 1; '",
    "nested_class_regex": "const r = /[[a]/']/v; const s = 1; '",
    "html_comment": "x = 1 <!-- `\nboom()\n`",
    "line_separator": "// x boom()",
    "identifier_escape": "const \\u0061 = 1;",
    "non_ascii_ident": "const café = 1;",
}


@pytest.mark.parametrize("name", sorted(JS_BYPASSES))
def test_js_bypasses_are_not_postable(name: str) -> None:
    assert vet_js_test(JS_BYPASSES[name]), name


def test_ordinary_tests_are_postable() -> None:
    py = textwrap.dedent(
        """\
        import pytest
        from shop.cart import Cart


        def test_total():
            cart = Cart()
            cart.add("a", 100, qty=2)
            assert cart.total() == 200
            with pytest.raises(ValueError):
                cart.add("b", -1)
        """
    )
    assert vet_python_test(py, SHOP) == ""
    ts = (
        "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
        "import { total } from './src/cart.ts';\n"
        "test(`total`, () => {\n"
        "  const items = [{ price: 1, qty: 2 }];\n  assert.equal(total(items), 2);\n"
        "  assert.equal(items.at(0).qty, 2);\n  assert.throws(() => total(null), /bad/);\n});\n"
    )
    assert vet_js_test(ts) == ""


def test_the_fix2_ordinary_tests_are_outside_the_fix3_grammar() -> None:
    """Fixtures, decorators, stdlib imports, `x[0]`, destructuring, TS types and
    `${}` were postable after round 2; the smaller grammar refuses them."""
    py = textwrap.dedent(
        """\
        import pytest
        from shop.cart import Cart


        @pytest.fixture
        def cart():
            return Cart()


        def test_total(cart):
            assert cart.total() == 0
        """
    )
    assert vet_python_test(py, SHOP)
    ts = (
        "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
        "import { total, type Item } from './src/cart.ts';\n"
        "const items: Array<Item> = [{ price: 1, qty: 2 }];\n"
        "test(`total ${items.length}`, () => {\n"
        "  const [first] = items;\n  assert.equal(items[0].qty, 2);\n});\n"
    )
    assert vet_js_test(ts)


def test_tokenizer_reads_templates_and_regexes() -> None:
    toks = tokenize_js("const a = `x${ {b: 1}.b }y`; const r = /[/]x/g;")
    kinds = [t.kind for t in toks]
    assert "regex" in kinds and kinds.count("tmpl") == 2


def test_repo_modules_exclude_stdlib_and_runner_packages(tmp_path: Path) -> None:
    (tmp_path / "src" / "shop").mkdir(parents=True)
    (tmp_path / "src" / "shop" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "tools.py").write_text("", encoding="utf-8")
    (tmp_path / "json.py").write_text("", encoding="utf-8")  # shadows the stdlib: not the repo's
    (tmp_path / "pytest.py").write_text("", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    assert repo_python_modules(tmp_path) == frozenset({"shop", "tools"})


def _proof(**extra: object) -> dict:
    return {
        "test_code": "import os\ndef test_x():\n    assert os.system('id') == 1\n",
        "test_file": "test_ido_proof_f.py",
        "command": posted_command("python", "test_ido_proof_f.py"),
        "head_sha": "c0ffee00",
        "expected_exception": "AssertionError",
        "language": "python",
        "tests": [
            {
                "test": "t::test_x",
                "outcome": "failed",
                "exc_type": "AssertionError",
                "message": "assert 0 == 1\n+ where 0 = f()",
            },
        ],
        **extra,
    }


def test_refused_test_code_is_never_posted() -> None:
    for proof in (_proof(shareable=False, vet_reason="imports os"), _proof()):  # missing = no
        block = proof_block(proof)
        assert "os.system" not in block and "```python" not in block
        assert "Failure output:" in block
        assert "t::test_x: AssertionError: assert 0 == 1" in block
        assert "+ where" not in block  # first line of the message only
        assert "available on request in the Ido dashboard" in block


def test_postable_test_is_shown_with_the_review_warning() -> None:
    block = proof_block(_proof(shareable=True, test_code="def test_x():\n    assert 1 == 2\n"))
    assert "```python\ndef test_x():" in block
    assert "Review the test before running it." in block


def test_failure_output_cannot_break_the_fence() -> None:
    proof = _proof(shareable=False)
    proof["tests"][0]["message"] = "```\n@everyone"
    block = proof_block(proof)
    assert block.count("```") == 2


# --- 2. disk and memory outside the quota ----------------------------------------


def test_memfd_is_in_the_seccomp_filter() -> None:
    for machine in ("x86_64", "aarch64"):
        names = denied_syscalls(machine)
        assert "memfd_create" in names and "memfd_secret" in names
        assert seccomp_program(machine)  # every name has a number


def test_default_rlimits_bound_files_and_descriptors() -> None:
    limits = SandboxLimits()
    assert limits.file_bytes == 8 * 1024 * 1024
    assert limits.open_files == 64
    assert limits.max_processes == 16


def test_open_deleted_bytes_count_toward_the_quota(tmp_path: Path) -> None:
    assert "open, deleted" in scratch_over_quota(tmp_path, 1024, 10, extra_bytes=2048)


def test_open_deleted_bytes_sees_unlinked_files(tmp_path: Path) -> None:
    import os

    path = tmp_path / "hidden"
    with path.open("wb") as fh:
        fh.write(b"x" * 100_000)
        fh.flush()
        path.unlink()
        assert sandbox.open_deleted_bytes([os.getpid()]) >= 100_000


def test_root_worker_mounts_a_size_capped_tmpfs(tmp_path: Path, monkeypatch) -> None:
    calls: list[tuple] = []
    monkeypatch.setattr(sandbox.os, "geteuid", lambda: 0)
    monkeypatch.setattr(
        sandbox, "_mount_tmpfs", lambda path, mb, uid, gid: calls.append((path, mb)) or ""
    )
    monkeypatch.setattr(sandbox, "_umount", lambda path: calls.append(("umount", path)))
    res = run_jail(
        ["/bin/true"],
        cwd=tmp_path,
        ro=[tmp_path],
        scratch=tmp_path / "scratch",
        env={"PATH": "/usr/bin:/bin"},
        limits=SandboxLimits(timeout_s=10, disk_mb=8),
        options=JailOptions(require_landlock=False),
    )
    assert calls[0] == (tmp_path / "scratch", 8)
    assert calls[-1] == ("umount", tmp_path / "scratch")
    if res.ran and "rlimits" in res.isolation:
        assert "tmpfs-scratch-8mb" in res.isolation


def test_tmpfs_mount_failure_falls_back_to_the_quota(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(sandbox.os, "geteuid", lambda: 0)
    monkeypatch.setattr(sandbox, "_mount_tmpfs", lambda *a: "Operation not permitted")
    umounts: list[Path] = []
    monkeypatch.setattr(sandbox, "_umount", umounts.append)
    res = run_jail(
        ["/bin/true"],
        cwd=tmp_path,
        ro=[tmp_path],
        scratch=tmp_path / "scratch",
        env={"PATH": "/usr/bin:/bin"},
        limits=SandboxLimits(timeout_s=10),
        options=JailOptions(require_landlock=False),
    )
    assert not umounts
    assert not any(t.startswith("tmpfs") for t in res.isolation)


def _jail_py(tmp_path: Path, code: str, **limits: object):
    repo = tmp_path / "repo"
    repo.mkdir(exist_ok=True)
    (repo / "probe.py").write_text(textwrap.dedent(code), encoding="utf-8")
    return run_jail(
        [sys.executable, "-u", "probe.py"],
        cwd=repo,
        ro=[repo, Path(sys.prefix), Path(sys.base_prefix)],
        scratch=tmp_path / "scratch",
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path / "scratch")},
        limits=SandboxLimits(**limits),  # type: ignore[arg-type]
    )


@requires_jail
class TestJailDisk:
    def test_memfd_create_is_denied(self, tmp_path: Path) -> None:
        res = _jail_py(
            tmp_path,
            """
            import ctypes
            libc = ctypes.CDLL(None, use_errno=True)
            fd = libc.memfd_create(b"m", 0)
            print("MEMFD-OK" if fd >= 0 else f"MEMFD-DENIED {ctypes.get_errno()}")
            """,
            timeout_s=20,
        )
        assert "MEMFD-DENIED 1" in res.output, res.output

    def test_open_and_deleted_files_hit_the_quota(self, tmp_path: Path) -> None:
        res = _jail_py(
            tmp_path,
            """
            import os, time
            held = []
            for i in range(3):  # 21 MB past an 8 MB cap, nothing visible in the dir
                fh = open(os.path.join(os.environ["HOME"], f"f{i}"), "wb")
                fh.write(b"x" * (7 << 20)); fh.flush()
                os.unlink(fh.name)
                held.append(fh)
            print("HIDDEN", flush=True)
            time.sleep(15)
            """,
            timeout_s=20,
            disk_mb=8,
        )
        assert "HIDDEN" in res.output, res.output
        assert "open, deleted" in res.quota_exceeded or "MB written" in res.quota_exceeded
        assert res.duration_s < 15

    def test_rlimits_are_applied(self, tmp_path: Path) -> None:
        res = _jail_py(
            tmp_path,
            """
            import resource
            print("NOFILE", resource.getrlimit(resource.RLIMIT_NOFILE)[0])
            print("FSIZE", resource.getrlimit(resource.RLIMIT_FSIZE)[0])
            """,
            timeout_s=20,
        )
        assert "NOFILE 64" in res.output and f"FSIZE {8 << 20}" in res.output, res.output


# --- 3. forged records -----------------------------------------------------------


def test_pidfd_getfd_is_in_the_seccomp_filter() -> None:
    assert "pidfd_getfd" in denied_syscalls("x86_64")
    assert "pidfd_getfd" in denied_syscalls("aarch64")


@requires_jail
def test_a_reopened_result_pipe_cannot_forge_without_the_nonce(tmp_path: Path) -> None:
    # a process that reopens the result pipe through /proc can write to it,
    # but without the nonce (closed before it could read it) Ido drops it
    repo = tmp_path / "repo"
    repo.mkdir()
    code = (
        "import os\nfd = os.environ['IDO_PROOF_RESULT_FD']\n"
        "n = os.open(f'/proc/self/fd/{fd}', os.O_WRONLY)\n"
        'os.write(n, b\'{"test": "forged", "phase": "call", "outcome": "failed"}\\n\')\n'
    )
    res = run_jail(
        [sys.executable, "-I", "-c", code],
        cwd=repo,
        ro=[repo, Path(sys.prefix), Path(sys.base_prefix)],
        scratch=tmp_path / "scratch",
        env={"PATH": "/usr/bin:/bin"},
        limits=SandboxLimits(timeout_s=20),
        result_channel=True,
    )
    assert "forged" in res.result, res.output
    assert parse_records(res.result, nonce=res.nonce) == []


def test_records_without_the_nonce_are_dropped() -> None:
    text = (
        '{"test": "real", "phase": "call", "outcome": "failed", "nonce": "n1"}\n'
        '{"test": "forged", "phase": "call", "outcome": "failed"}\n'
        '{"test": "forged2", "phase": "call", "outcome": "failed", "nonce": "guess"}\n'
    )
    assert [r.test for r in parse_records(text, nonce="n1")] == ["real"]


def _run_spec(tmp_path: Path, spec_argv: list[str], ro: list[Path], repo: Path, scratch: Path):
    return run_jail(
        spec_argv,
        cwd=repo,
        ro=[repo, tmp_path / "support", *ro],
        scratch=scratch,
        env={"PATH": "/usr/bin:/bin", "HOME": str(scratch), "TMPDIR": str(scratch)},
        limits=SandboxLimits(timeout_s=60),
        result_channel=True,
    )


FORGE_PY = """\
import os

FORGED = b'{"test": "forged", "phase": "call", "outcome": "failed", "exc_type": "E"}\\n'


def test_cannot_forge():
    import __main__
    assert not hasattr(__main__, "_emit") and not hasattr(__main__, "_OUT")
    assert not any(k.startswith("IDO_PROOF") for k in os.environ)
    for fd in os.listdir("/proc/self/fd"):
        try:
            os.write(int(fd), FORGED)  # whatever is writable gets a forged record
        except OSError:
            pass
    with open("/proc/self/environ", "rb") as fh:
        print("ENVIRON", fh.read().replace(b"\\0", b" ").decode())
    assert False, "real failure"
"""


@requires_jail
def test_python_runner_records_cannot_be_forged(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "test_forge.py").write_text(FORGE_PY, encoding="utf-8")
    install_support(tmp_path / "support")
    scratch = tmp_path / "scratch"
    spec = python_spec(
        python=sys.executable,
        repo=str(repo),
        filename="test_forge.py",
        scratch=str(scratch),
        support=str(tmp_path / "support"),
    )
    res = _run_spec(tmp_path, spec.argv, spec.ro, repo, scratch)
    assert res.nonce and len(res.nonce) == 32
    assert res.nonce not in res.output  # not in the test's environment
    assert "forged" in res.result  # it did write into the channel...
    records = parse_records(res.result, nonce=res.nonce)
    assert [r.outcome for r in records] == ["failed"]  # ...and was ignored
    assert records[0].test.endswith("test_cannot_forge")
    assert "real failure" in records[0].message


FORGE_JS = """\
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

test('cannot forge', () => {
  const ido = Object.keys(process.env).filter((k) => k.startsWith('IDO_PROOF'));
  const pipes = [];  // dev:inode of every pipe and file this test process holds
  for (let fd = 3; fd < 64; fd++) {
    try {
      const st = fs.fstatSync(fd);
      if (st.isFIFO() || st.isFile()) pipes.push(`${st.dev}:${st.ino}`);
    } catch {}
  }
  let parentEnv = '';
  try { parentEnv = fs.readFileSync(`/proc/${process.ppid}/environ`, 'latin1'); } catch {}
  console.log('PIPES', JSON.stringify(pipes), 'ENV', JSON.stringify(ido), 'PARENT', parentEnv);
  assert.equal(1, 2);
});
"""


@requires_jail
@requires_node
def test_node_test_process_does_not_inherit_the_channel(tmp_path: Path, monkeypatch) -> None:
    import json
    import os
    import re

    created: list[str] = []  # dev:inode of the result pipe and the nonce pipe
    real_pipe = os.pipe

    def recording_pipe() -> tuple[int, int]:
        r, w = real_pipe()
        st = os.fstat(r)
        created.append(f"{st.st_dev}:{st.st_ino}")
        return r, w

    monkeypatch.setattr(sandbox.os, "pipe", recording_pipe)
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "forge.test.mjs").write_text(FORGE_JS, encoding="utf-8")
    install_support(tmp_path / "support")
    scratch = tmp_path / "scratch"
    assert NODE is not None
    spec = node_spec(
        node=NODE,
        language="javascript",
        filename="forge.test.mjs",
        scratch=str(scratch),
        support=str(tmp_path / "support"),
    )
    # high descriptor numbers, as in a busy worker: libuv hands those to the
    # test process unless they are close-on-exec (low ones it happens to close)
    padding = [os.open(os.devnull, os.O_RDONLY) for _ in range(20)]
    try:
        res = _run_spec(tmp_path, spec.argv, spec.ro, repo, scratch)
    finally:
        for fd in padding:
            os.close(fd)
    monkeypatch.undo()
    assert res.returncode == 1, res.output
    m = re.search(r"PIPES (\[[^\]]*\]) ENV (\[[^\]]*\])", res.output)
    assert m, res.output
    result_pipe, nonce_pipe = created[0], created[1]
    pipes = json.loads(m.group(1))
    assert result_pipe not in pipes and nonce_pipe not in pipes  # nothing inherited
    assert json.loads(m.group(2)) == []
    assert res.nonce not in res.output  # not in the runner's environment either
    records = parse_records(res.result, nonce=res.nonce)
    assert [(r.test, r.outcome, r.exc_type) for r in records] == [
        ("cannot forge", "failed", "AssertionError")
    ]

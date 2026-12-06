"""Regression tests for fix 7 of PR #39.

1. MEDIUM: "reproduces the production error" was a substring check of the
   short type name in the before-fix output (an event without a type
   defaulted to "Error", which every pytest AssertionError contains; the
   name could also come from the test's name or echoed source). It now
   comes from the structured records of Ido's own runner: the exact type
   (module.QualName), raised from repository code, never from the test.
   A missing or generic production type is never proven (PR only).
2. LOW: the stored proof carries VET_VERSION; a proof made under older
   rules does not auto-merge on its old flags.
3. LOW: tree_fingerprint hashes the bodies of the .py files the index reads
   and records the mode of directories.
4. LOW: the two RepoIndex scans run under the job's time budget and fail
   closed (not vetted, PR only) when it runs out.

No network, no model spend: canned runners, the fake GitHub client, and
(when the host has it) the real Landlock jail with a tiny local repo.
"""

from __future__ import annotations

import io
import logging
import os
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from ido.db.models_prodfix import IncidentStatus
from ido.prodfix.config import PRODFIX_JOB_TIMEOUT_SECONDS
from ido.prodfix.crashsite import CrashSite, innermost_repo_frame
from ido.prodfix.events import parse_event
from ido.prodfix.prove import (
    GENERIC_ERROR_TYPES,
    VET_VERSION,
    _vet_on_both,
    production_type_problem,
    prove_fix,
    type_matches,
)
from ido.prodfix.sandbox import RunResult, SandboxConfig, sandbox_problem
from ido.prodfix.worker import Deps, merge_check, process_incident, proven_from, vet_deadline
from ido.proof.runners import RunRecord, StackFrame
from ido.proof.stage import tree_fingerprint
from ido.proof.vet import IndexDeadline, RepoIndex
from tests.integration import test_prodfix_flow as flow
from tests.integration.test_prodfix_fix2 import _gates, _run
from tests.integration.test_prodfix_flow import (
    AGREE,
    FIX_OUTPUT,
    GENERIC_ERROR,
    PRICING,
    REGRESSION_TEST,
    _github,
    _incident,
    _ops,
    _repo,
    _scripted_runner,
    _setenv,
    passed,
    repro_records,
)

client = flow.client
prodfix_env = flow.prodfix_env

FIXED = (
    "def average_order_value(orders):\n"
    "    if not orders:\n"
    "        return 0.0\n"
    '    total = sum(o["amount"] for o in orders)\n'
    "    return total / len(orders)\n"
)
TEST_PATH = "tests/test_prodfix_pricing.py"


def _tarball(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(f"top/{name}")
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


SHOP = _tarball({"shop/__init__.py": "", "shop/pricing.py": PRICING})
# the production crash frame of GENERIC_ERROR, mapped to the repository (fix 8)
CRASH = CrashSite("shop/pricing.py", 3, "average_order_value", PRICING)


def _rec(qualname: str, frames: list[str], *, exc_type: str = "") -> RunRecord:
    return RunRecord(
        test="t::x",
        phase="call",
        outcome="failed",
        exc_type=exc_type or qualname.rsplit(".", 1)[-1],
        exc_qualname=qualname,
        frames=frames,
    )


def _prove_with(records_for, *, error_type: str = "ZeroDivisionError", before_rc: int = 1, **kw):  # noqa: ANN001, ANN003, ANN202
    calls: list[int] = []

    def runner(argv: list[str], cwd: Path) -> RunResult:
        calls.append(1)
        if len(calls) == 1:
            return RunResult(before_rc, "E   ZeroDivisionError", False, "jail", records_for(cwd))
        return passed(isolation="jail")

    kw.setdefault("crash", CRASH)
    kw.setdefault("error_message", "division by zero")
    return prove_fix(
        SHOP,
        fix_path="shop/pricing.py",
        fixed_content=FIXED,
        test_path=TEST_PATH,
        test_code=kw.pop("test_code", REGRESSION_TEST),
        error_type=error_type,
        test_command=[],
        runner=runner,
        **kw,
    )


# --- 1. reproduces_error from the structured records ---------------------------------


class TestProductionType:
    @pytest.mark.parametrize("name", ["", "  ", *sorted(GENERIC_ERROR_TYPES), "builtins.Exception"])
    def test_missing_or_generic_type_is_a_problem(self, name: str) -> None:
        assert production_type_problem(name)

    @pytest.mark.parametrize("name", ["ZeroDivisionError", "KeyError", "app.billing.PaymentError"])
    def test_specific_type_is_fine(self, name: str) -> None:
        assert production_type_problem(name) == ""

    def test_exact_qualified_match(self) -> None:
        rec = _rec("shop.errors.PaymentError", [])
        assert type_matches("shop.errors.PaymentError", rec)
        assert not type_matches("other.PaymentError", rec)
        assert not type_matches("PaymentError", rec)  # python: the bare name is a builtin
        assert not type_matches("shop.errors.PaymentErrorX", rec)

    def test_builtins_match_bare_and_prefixed(self) -> None:
        rec = _rec("builtins.KeyError", [])
        assert type_matches("KeyError", rec) and type_matches("builtins.KeyError", rec)
        assert not type_matches("Error", rec) and not type_matches("Key", rec)

    def test_javascript_record_has_no_module(self) -> None:
        rec = RunRecord("t", "call", "failed", exc_type="TypeError")
        assert type_matches("TypeError", rec)
        assert not type_matches("x.TypeError", rec)

    def test_sentry_module_qualifies_the_type(self) -> None:
        def event(exc: dict) -> dict:
            frame = {"filename": "shop/pricing.py", "lineno": 3, "in_app": True}
            return {
                "event": {"exception": {"values": [{**exc, "stacktrace": {"frames": [frame]}}]}}
            }

        err = parse_event(
            event({"type": "PaymentError", "module": "shop.errors"}), repository="o/r"
        )
        assert err.error_type == "shop.errors.PaymentError"
        err = parse_event(event({"type": "KeyError", "module": "builtins"}), repository="o/r")
        assert err.error_type == "KeyError"
        assert parse_event(event({}), repository="o/r").error_type == ""

    def test_generic_event_without_type_has_no_default(self) -> None:
        body = {k: v for k, v in GENERIC_ERROR.items() if k != "error_type"}
        assert parse_event(body, repository=flow.REPO).error_type == ""


class TestRaisedFromRepo:
    """The fix 7 rule, now on the innermost-first stack (ido.prodfix.crashsite)."""

    def test_needs_a_repo_frame_inside_the_test(self, tmp_path: Path) -> None:
        t = StackFrame(str(tmp_path / TEST_PATH), 5, "test_x")
        src = StackFrame(str(tmp_path / "shop/pricing.py"), 3, "average_order_value")
        lib = StackFrame("/usr/lib/python3/json/decoder.py", 1, "decode")

        def where(*stack: StackFrame) -> str:
            found = innermost_repo_frame(list(stack), tmp_path, TEST_PATH, javascript=False)
            return "" if isinstance(found, str) else found[1]

        assert where(src, t) == "shop/pricing.py"
        assert where(lib, src, t) == "shop/pricing.py"
        assert where(t) == ""  # the test raised it
        # a callback from the test, called by repository code, raised it
        assert where(t, src, t) == ""
        assert where(src) == ""  # no test frame
        assert where(lib, t) == ""
        outside = StackFrame(str(tmp_path.parent / "elsewhere.py"), 1, "f")
        assert where(outside, t) == ""


class TestReproducesError:
    def test_records_from_repository_code_reproduce(self) -> None:
        proof = _prove_with(lambda cwd: repro_records(cwd))
        assert proof.reproduces_error and proof.regression_proven
        assert proof.raised == "builtins.ZeroDivisionError"
        assert proof.raised_from == "shop/pricing.py:3 in average_order_value"

    def test_type_name_in_the_output_alone_is_not_enough(self) -> None:
        proof = _prove_with(lambda cwd: ())  # output says ZeroDivisionError, no records
        assert proof.failed_before and not proof.reproduces_error
        assert not proof.regression_proven

    def test_assertion_failure_does_not_reproduce(self) -> None:
        proof = _prove_with(lambda cwd: repro_records(cwd, qualname="builtins.AssertionError"))
        assert not proof.reproduces_error and proof.raised == "builtins.AssertionError"

    def test_test_raising_the_type_itself_does_not_reproduce(self) -> None:
        proof = _prove_with(lambda cwd: repro_records(cwd, source=""))
        assert not proof.reproduces_error

    @pytest.mark.parametrize("error_type", ["", "Error", "Exception", "AssertionError"])
    def test_missing_or_generic_type_is_never_proven(self, error_type: str) -> None:
        q = "builtins." + (error_type or "Exception")
        proof = _prove_with(lambda cwd: repro_records(cwd, qualname=q), error_type=error_type)
        assert proof.type_problem and not proof.regression_proven
        assert proof.to_dict()["regression_proven"] is False

    def test_generic_event_type_blocks_auto_merge(self, db_session, monkeypatch) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_AUTO_MERGE_THRESHOLD", "0")
        body = {**GENERIC_ERROR, "error_type": "RuntimeError"}
        runner = _scripted_runner(qualname="builtins.RuntimeError")
        _repo_, incident, gh, status = _run(db_session, body, runner=runner)
        gates = _gates(incident)
        assert gates["regression_proven"] is False
        detail = next(g for g in incident.decision["gates"] if g["name"] == "regression_proven")
        assert "too generic" in detail["detail"]
        assert status == IncidentStatus.needs_human.value and not _ops(gh, "merge_pull")
        assert (
            "PR only: the production error type RuntimeError" in _ops(gh, "create_pull")[0]["body"]
        )

    def test_event_without_type_blocks_auto_merge(self, db_session, monkeypatch) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_AUTO_MERGE_THRESHOLD", "0")
        body = {k: v for k, v in GENERIC_ERROR.items() if k != "error_type"}
        _repo_, incident, gh, status = _run(db_session, body)
        assert _gates(incident)["regression_proven"] is False
        assert status == IncidentStatus.needs_human.value
        assert "unknown error" in _ops(gh, "create_pull")[0]["title"]


JAIL = SandboxConfig(timeout_s=60)
needs_jail = pytest.mark.skipif(bool(sandbox_problem(JAIL)), reason="Landlock jail unavailable")

ERRORS = "class PaymentError(Exception):\n    pass\n"
CHARGE = (
    "from shop.errors import PaymentError\n\n\n"
    "def charge(amount):\n"
    "    if amount <= 0:\n"
    "        raise PaymentError('bad amount')\n"
    "    return amount\n"
)
CHARGE_FIXED = CHARGE.replace("raise PaymentError('bad amount')", "return 0")
CHARGE_TEST = (
    "from shop.charge import charge\n\n\n"
    "def test_zero_amount_does_not_raise():\n"
    "    assert charge(0) == 0\n"
)


@needs_jail
class TestRealJail:
    def _prove(self, error_type: str, test_code: str = CHARGE_TEST, **files: str):  # noqa: ANN003, ANN202
        from ido.prodfix.prove import default_runner

        tree = {"shop/__init__.py": "", "shop/errors.py": ERRORS, "shop/charge.py": CHARGE}
        return prove_fix(
            _tarball({**tree, **files}),
            fix_path="shop/charge.py",
            fixed_content=CHARGE_FIXED,
            test_path="tests/test_charge.py",
            test_code=test_code,
            error_type=error_type,
            test_command=[],
            runner=default_runner(JAIL),
            crash=CrashSite("shop/charge.py", 6, "charge", CHARGE),
        )

    def test_custom_type_from_repo_code_is_proven(self) -> None:
        proof = self._prove("shop.errors.PaymentError")
        assert proof.reproduces_error, (proof.raised, proof.before_output)
        assert proof.raised == "shop.errors.PaymentError"
        assert proof.raised_from == "shop/charge.py:6 in charge"
        assert proof.regression_proven and proof.test_vetted, proof.vet_problem

    def test_wrong_module_is_not_proven(self) -> None:
        proof = self._prove("billing.PaymentError")
        assert proof.failed_before and not proof.reproduces_error

    def test_type_name_in_the_test_name_is_not_a_reproduction(self) -> None:
        # the old substring rule: "PaymentError" appears in the output
        code = "def test_payment_error_PaymentError():\n    assert 1 == 2, 'PaymentError'\n"
        proof = self._prove("shop.errors.PaymentError", test_code=code)
        assert proof.failed_before and "PaymentError" in proof.before_output
        assert not proof.reproduces_error and proof.raised == "builtins.AssertionError"


# --- 2. VET_VERSION ---------------------------------------------------------------------


class TestVetVersion:
    def test_proof_dict_carries_it(self) -> None:
        proof = _prove_with(lambda cwd: repro_records(cwd))
        assert proof.to_dict()["vet_version"] == VET_VERSION

    @pytest.mark.parametrize("version", [None, 1, VET_VERSION - 1, str(VET_VERSION)])
    def test_old_or_missing_version_is_not_proven(self, version) -> None:  # noqa: ANN001
        proof = {"ran": True, "failed_before": True, "reproduces_error": True, "passed_after": True}
        if version is not None:
            proof["vet_version"] = version
        ok, why = proven_from(proof)
        assert not ok and "older rules" in why

    def test_merge_check_refuses_a_proof_from_older_rules(self, db_session) -> None:
        repo, incident, gh, status = _run(db_session)
        assert status == IncidentStatus.pr_open.value
        evidence = dict(incident.evidence)
        evidence["proof"] = {**evidence["proof"], "vet_version": VET_VERSION - 1}
        incident.evidence = evidence
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")
        gates = {g["name"]: g for g in incident.decision["gates_at_merge_check"]}
        assert gates["test_vetted"]["ok"] is False
        assert "older rules" in gates["test_vetted"]["detail"]
        assert gates["regression_proven"]["ok"] is False


# --- 3. the fingerprint reads the bodies the index reads ---------------------------------


class TestFingerprintBodies:
    def _frozen_lstat(self, monkeypatch) -> None:  # noqa: ANN001
        """A file system whose mtime / ctime / inode never change (coarse clocks)."""
        real = Path.lstat

        def lstat(self: Path) -> os.stat_result:
            st = real(self)
            fields = list(st)
            fields[1] = 1  # st_ino
            fields[7] = fields[8] = fields[9] = 1_700_000_000  # atime, mtime, ctime
            return os.stat_result(fields)

        monkeypatch.setattr(Path, "lstat", lstat)

    def test_same_size_same_times_edit_changes_it(self, tmp_path: Path, monkeypatch) -> None:
        self._frozen_lstat(monkeypatch)
        (tmp_path / "calc.py").write_text("def a(x):\n    return x\n", encoding="utf-8")
        before = tree_fingerprint(tmp_path)
        (tmp_path / "calc.py").write_text("def b(x):\n    return x\n", encoding="utf-8")
        assert tree_fingerprint(tmp_path) != before

    def test_directory_mode_changes_it(self, tmp_path: Path, monkeypatch) -> None:
        self._frozen_lstat(monkeypatch)
        (tmp_path / "pkg").mkdir()
        before = tree_fingerprint(tmp_path)
        (tmp_path / "pkg").chmod(0o500)
        try:
            assert tree_fingerprint(tmp_path) != before
        finally:
            (tmp_path / "pkg").chmod(0o700)

    def test_files_over_the_cap_are_not_read(self, tmp_path: Path, monkeypatch) -> None:
        from ido.proof import stage

        monkeypatch.setattr(stage, "_PY_MAX_SOURCE_BYTES", 10)
        (tmp_path / "big.py").write_text("x = 1  # over ten bytes\n", encoding="utf-8")
        reads: list[Path] = []
        real = Path.read_bytes

        def read_bytes(self: Path) -> bytes:
            reads.append(self)
            return real(self)

        monkeypatch.setattr(Path, "read_bytes", read_bytes)
        tree_fingerprint(tmp_path)
        assert reads == []


# --- 4. the index scans run under the job's time budget -----------------------------------


class TestIndexBudget:
    def test_repo_index_stops_past_its_deadline(self, tmp_path: Path) -> None:
        (tmp_path / "m.py").write_text("x = 1\n", encoding="utf-8")
        with pytest.raises(IndexDeadline):
            RepoIndex.from_root(tmp_path, deadline=time.monotonic() - 1)
        index = RepoIndex.from_root(tmp_path, deadline=time.monotonic() + 60)
        index._deadline = time.monotonic() - 1  # runs out during the scan
        with pytest.raises(IndexDeadline):
            index.tainted()

    def test_vetting_fails_closed_and_logs(self, tmp_path: Path, caplog) -> None:  # noqa: ANN001
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        with caplog.at_level(logging.WARNING, logger="ido.prodfix.prove"):
            problem = _vet_on_both(
                REGRESSION_TEST,
                test_path=TEST_PATH,
                fix_path="shop/pricing.py",
                unfixed=tmp_path / "a",
                fixed=tmp_path / "b",
                deadline=time.monotonic() - 1,
            )
        assert "time budget" in problem
        assert any("time budget" in r.getMessage() for r in caplog.records)

    def test_prove_fix_out_of_time_is_not_vetted(self) -> None:
        proof = _prove_with(lambda cwd: repro_records(cwd), vet_deadline=time.monotonic() - 1)
        assert not proof.test_vetted and "time budget" in proof.vet_problem
        assert proof.ran  # the test still runs: the PR shows what it does

    def test_deadline_reserves_the_sandbox_runs(self) -> None:
        s = SimpleNamespace(prodfix_sandbox_timeout_seconds=120)
        assert vet_deadline(0.0, s, []) == PRODFIX_JOB_TIMEOUT_SECONDS - 2 * 120 - 60  # type: ignore[arg-type]
        assert vet_deadline(0.0, s, ["pytest"]) == PRODFIX_JOB_TIMEOUT_SECONDS - 3 * 120 - 60  # type: ignore[arg-type]

    def test_job_out_of_time_opens_a_pr_only(self, db_session, monkeypatch) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_AUTO_MERGE_THRESHOLD", "0")
        repo = _repo(db_session)
        incident = _incident(db_session, None, authenticated=True)
        gh = _github()
        deps = Deps(
            github=gh,
            fix_llm=flow.FakeLLM([FIX_OUTPUT]),
            verify_llm=flow.FakeLLM([AGREE]),
            runner=_scripted_runner(),
            started=time.monotonic() - PRODFIX_JOB_TIMEOUT_SECONDS,  # the budget is gone
        )
        status = process_incident(db_session, incident, repo, deps)
        gates = _gates(incident)
        assert gates["test_vetted"] is False
        assert "time budget" in incident.evidence["proof"]["vet_problem"]
        assert status == IncidentStatus.needs_human.value and not _ops(gh, "merge_pull")

"""Regression tests for fix 6 of PR #39 (after merging dd-proof fixes 6-10).

1. HIGH: since dd-proof resolves every imported name against the tree's
   source (RepoIndex), a bare set of module names fails closed. prodfix
   still passed one, so every regression test was "not vetted" and no fix
   could auto-merge. prodfix now indexes BOTH trees the test runs on (the
   unfixed copy and the patched copy), afresh, from the copies themselves.
2. HIGH: the auto-merge needs a real PROVEN result as a hard gate (failed
   before with the production error type, passed after), recomputed from
   the stored steps at merge time, not only through the confidence score.
3. MEDIUM: HeadIndexCache (deferred PR-comment proofs) was keyed by head
   sha (and path) only; it now also checks a fingerprint of the tree, so an
   index is never returned for different content. prodfix never uses it.
4. The two migration branches (prodfix_0003, proof_0002) are one head again
   (tests/integration/test_proof_fix9.py::TestIndex).

No network, no model spend: canned runners and the fake GitHub client.
"""

from __future__ import annotations

import io
import os
import tarfile
from pathlib import Path

import pytest

from ido.db.models_prodfix import IncidentStatus
from ido.prodfix.crashsite import CrashSite
from ido.prodfix.prove import VET_VERSION, prove_fix
from ido.prodfix.sandbox import RunResult
from ido.prodfix.worker import merge_check, proven_from
from ido.proof import stage
from ido.proof.stage import HeadIndexCache, tree_fingerprint
from tests.integration import test_prodfix_flow as flow
from tests.integration.test_prodfix_fix2 import _gates, _run
from tests.integration.test_prodfix_flow import (
    PRICING,
    REGRESSION_TEST,
    _ops,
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


def _prove(*, fixed: str = FIXED, test_code: str = REGRESSION_TEST, runner=None):  # noqa: ANN001, ANN202
    seen: list[tuple[Path, str]] = []

    def record(argv: list[str], cwd: Path) -> RunResult:
        seen.append((cwd, (cwd / "shop/pricing.py").read_text(encoding="utf-8")))
        if len(seen) == 1:
            return RunResult(
                1, "E   ZeroDivisionError: division by zero", False, "process", repro_records(cwd)
            )
        return passed()

    proof = prove_fix(
        SHOP,
        fix_path="shop/pricing.py",
        fixed_content=fixed,
        test_path="tests/test_prodfix_pricing.py",
        test_code=test_code,
        error_type="ZeroDivisionError",
        test_command=[],
        runner=runner or record,
        crash=CrashSite("shop/pricing.py", 3, "average_order_value", PRICING),
        error_message="division by zero",
    )
    return proof, seen


# --- 1. the test is vetted against the trees it runs on ------------------------------


class TestVettedOnBothTrees:
    def test_behaviour_test_is_vetted_and_proven(self) -> None:
        proof, _seen = _prove()
        assert proof.test_vetted, proof.vet_problem
        assert proof.regression_proven

    def test_the_after_run_sees_the_patched_tree_on_its_own_copy(self) -> None:
        proof, seen = _prove()
        assert [content for _cwd, content in seen] == [PRICING, FIXED]
        assert seen[0][0] != seen[1][0]  # never the same copy
        assert proof.steps == ["before fix: exit 1", "after fix: exit 0"]

    def test_name_removed_by_the_fix_is_refused_on_the_fixed_tree(self) -> None:
        renamed = FIXED.replace("def average_order_value", "def mean_order_value")
        proof, _seen = _prove(fixed=renamed)
        assert not proof.test_vetted
        assert proof.vet_problem.startswith("on the fixed tree: ")
        assert "average_order_value" in proof.vet_problem

    def test_name_only_the_fix_adds_is_refused_on_the_unfixed_tree(self) -> None:
        fixed = FIXED + "\n\ndef safe_average(orders):\n    return 0.0\n"
        code = REGRESSION_TEST.replace("average_order_value", "safe_average")
        proof, _seen = _prove(fixed=fixed, test_code=code)
        assert not proof.test_vetted
        assert not proof.vet_problem.startswith("on the fixed tree")
        assert "safe_average" in proof.vet_problem

    def test_module_set_alone_fails_closed(self) -> None:
        from ido.prodfix.testvet import vet_regression_test

        problem = vet_regression_test(
            REGRESSION_TEST,
            test_path="tests/test_p.py",
            fix_path="shop/pricing.py",
            repo_modules=frozenset({"shop"}),
        )
        assert problem  # no sources: no repository import can be resolved

    def test_prodfix_shares_no_index_with_the_deferred_proofs(self, monkeypatch) -> None:
        def refuse(*_a, **_k):  # noqa: ANN002, ANN003, ANN202
            raise AssertionError("prodfix must not use the deferred proofs' index cache")

        monkeypatch.setattr(HeadIndexCache, "get", refuse)
        monkeypatch.setattr(stage.HeadIndex, "index", refuse)
        proof, _seen = _prove()
        assert proof.test_vetted, proof.vet_problem


# --- 2. auto-merge needs a real PROVEN result -----------------------------------------


class TestProvenIsAHardGate:
    @pytest.mark.parametrize(
        ("runner", "why"),
        [
            (_scripted_runner(before_rc=0), "did not fail before"),
            (_scripted_runner(after_rc=1), "did not pass after"),
        ],
    )
    def test_unproven_fix_never_merges_even_at_threshold_zero(
        self, db_session, monkeypatch, runner, why
    ) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_AUTO_MERGE_THRESHOLD", "0")
        _repo, incident, gh, status = _run(db_session, runner=runner)
        gates = _gates(incident)
        assert gates["confidence"] is True  # the score alone would let it through
        assert [n for n, ok in gates.items() if not ok] == ["regression_proven"]
        detail = next(g for g in incident.decision["gates"] if g["name"] == "regression_proven")
        assert why in detail["detail"]
        assert status == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")

    def test_failure_with_another_error_type_is_not_proven(self, db_session, monkeypatch) -> None:
        _setenv(monkeypatch, "IDO_PRODFIX_AUTO_MERGE_THRESHOLD", "0")

        def runner(argv: list[str], cwd: Path) -> RunResult:
            if not runner.calls:  # type: ignore[attr-defined]
                runner.calls.append(1)  # type: ignore[attr-defined]
                return RunResult(1, "E   ImportError: no module", False, "process")
            return RunResult(0, "1 passed", False, "process")

        runner.calls = []  # type: ignore[attr-defined]
        _repo, incident, _gh, status = _run(db_session, runner=runner)
        assert _gates(incident)["regression_proven"] is False
        assert status == IncidentStatus.needs_human.value

    def test_proven_fix_passes_the_gate(self, db_session) -> None:
        _repo, incident, _gh, status = _run(db_session)
        assert _gates(incident)["regression_proven"] is True
        assert status == IncidentStatus.pr_open.value

    def test_merge_check_recomputes_proven_from_the_steps(self, db_session) -> None:
        repo, incident, gh, status = _run(db_session)
        assert status == IncidentStatus.pr_open.value
        evidence = dict(incident.evidence)
        # the summary flag says proven, the recorded after-run does not
        evidence["proof"] = {**evidence["proof"], "passed_after": False}
        assert evidence["proof"]["regression_proven"] is True
        incident.evidence = evidence
        assert merge_check(db_session, incident, repo, gh) == IncidentStatus.needs_human.value
        assert not _ops(gh, "merge_pull")

    @pytest.mark.parametrize(
        "proof",
        [
            {},
            {"ran": False, "failed_before": True, "reproduces_error": True, "passed_after": True},
            {"ran": True, "failed_before": True, "reproduces_error": False, "passed_after": True},
            {"ran": True, "failed_before": "yes", "reproduces_error": True, "passed_after": True},
            {"regression_proven": True},
        ],
    )
    def test_proven_from_fails_closed(self, proof: dict) -> None:
        assert proven_from(proof)[0] is False

    def test_proven_from_needs_every_step(self) -> None:
        ok = {
            "ran": True,
            "failed_before": True,
            "reproduces_error": True,
            "passed_after": True,
            "vet_version": VET_VERSION,
        }
        assert proven_from(ok)[0] is True


# --- 3. the deferred proofs' index cache checks the tree's content --------------------

HEAD = "a" * 40


class TestHeadIndexCacheFingerprint:
    def _tree(self, root: Path) -> Path:
        (root / "calc.py").write_text("def alpha(x):\n    return x\n", encoding="utf-8")
        (root / "pkg").mkdir()
        (root / "pkg" / "__init__.py").write_text("", encoding="utf-8")
        return root

    def test_same_sha_same_path_changed_content_gets_a_new_index(self, tmp_path: Path) -> None:
        root = self._tree(tmp_path)
        cache = HeadIndexCache()
        one = cache.get(HEAD, root)
        assert not one.index().patched("calc.alpha")
        # same size, same sha, same path: different content
        (root / "pkg" / "__init__.py").write_text("import calc\ncalc.alpha = 1\n", encoding="utf-8")
        two = cache.get(HEAD, root)
        assert two is not one
        assert two.index().patched("calc.alpha")
        assert cache.get(HEAD, root) is two
        assert cache.builds == 2  # the replaced index's build still counts

    def test_rewrite_with_identical_size_and_mtime_is_still_seen(self, tmp_path: Path) -> None:
        root = self._tree(tmp_path)
        path = root / "calc.py"
        before = path.stat()
        cache = HeadIndexCache()
        one = cache.get(HEAD, root)
        path.write_text("def alpha(x):\n    return 0\n", encoding="utf-8")
        os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
        assert path.stat().st_size == before.st_size
        assert cache.get(HEAD, root) is not one  # ctime moved

    @pytest.mark.parametrize("change", ["add", "delete", "symlink", "nested_proof_name"])
    def test_any_tree_change_misses(self, tmp_path: Path, change: str) -> None:
        root = self._tree(tmp_path)
        cache = HeadIndexCache()
        one = cache.get(HEAD, root)
        if change == "add":
            (root / "extra.py").write_text("y = 1\n", encoding="utf-8")
        elif change == "delete":
            (root / "calc.py").unlink()
        elif change == "symlink":
            (root / "link.py").symlink_to(root / "calc.py")
        else:  # only the stage's own ROOT-level proof files are left out
            (root / "pkg" / "test_ido_proof_x.py").write_text("x = 1\n", encoding="utf-8")
        assert cache.get(HEAD, root) is not one

    def test_root_level_proof_tests_keep_the_index(self, tmp_path: Path) -> None:
        root = self._tree(tmp_path)
        cache = HeadIndexCache()
        one = cache.get(HEAD, root)
        (root / "test_ido_proof_k1.py").write_text("import calc\n", encoding="utf-8")
        (root / "ido_proof_k1.test.mjs").write_text("//\n", encoding="utf-8")
        assert cache.get(HEAD, root) is one

    def test_other_path_same_content_and_sha_misses(self, tmp_path: Path) -> None:
        (tmp_path / "a").mkdir()
        (tmp_path / "b").mkdir()
        a, b = self._tree(tmp_path / "a"), self._tree(tmp_path / "b")
        cache = HeadIndexCache()
        assert cache.get(HEAD, a) is not cache.get(HEAD, b)

    def test_fingerprint_of_a_missing_tree_never_matches_a_real_one(self, tmp_path: Path) -> None:
        missing = tmp_path / "nope"
        assert tree_fingerprint(missing) != tree_fingerprint(self._tree(tmp_path))
        assert tree_fingerprint(tmp_path) == tree_fingerprint(tmp_path)

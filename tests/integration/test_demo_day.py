"""The offline demo-day kit (`ido demo-day`, examples/demo-day, APPROVAL P0-6).

One run of all four PRs, end to end on the real pipeline with canned model
answers and a recording fake GitHub, under 60 s. It asserts what the
audience must see: (a) PROVEN with the failing test, (b) money/data risk
HIGH on the exact lines, (c) the one-line silence + receipt, (d) the proven
fix PR, merged once CI is green. The transcript must also match the
committed expected outputs in examples/demo-day/expected/.
"""

from __future__ import annotations

import re
import time
from pathlib import Path

import pytest

from ido.demo import demo_day
from ido.prodfix.sandbox import SandboxConfig, sandbox_problem
from ido.proof.sandbox import jail_probe

JAIL_PROBLEM = jail_probe(True) or sandbox_problem(SandboxConfig(timeout_s=60, memory_mb=1024))
RECEIPT_RE = re.compile(r"^\*(\d+) findings? · cost \$0\.000 · model canned-demo .* · \d+s\*$")


@pytest.fixture(scope="module")
def run() -> tuple[dict[str, demo_day.ScenarioResult], float]:
    # module-scoped: the conftest's per-test env is not active here, so the
    # kit's own offline_env (a throwaway sqlite, every flag set and restored)
    # is what isolates it
    t0 = time.monotonic()
    results = demo_day.run_demo_day()
    return {r.key: r for r in results}, time.monotonic() - t0


def test_all_four_run_offline_under_60_seconds(run) -> None:
    results, elapsed = run
    assert list(results) == ["a", "b", "c", "d"]
    assert elapsed < 60, f"the offline demo took {elapsed:.1f} s"


def test_a_off_by_one_is_proven(run) -> None:
    a = run[0]["a"]
    assert [(c.path, c.line) for c in a.inline] == [("shop/cart.py", 14)]
    body = a.inline[0].body
    assert "Bulk discount starts one unit late" in body
    assert a.check and a.check["conclusion"] == "failure"
    # the proof job edits the SAME check run: one create, conclusion kept
    assert a.check["output"]["title"].startswith("Ido: 1 issue, ")
    if JAIL_PROBLEM:
        pytest.skip(f"sandbox unavailable here: {JAIL_PROBLEM}")
    assert a.check["output"]["title"] == "Ido: 1 issue, 1 proven"
    assert a.check["output"]["summary"].startswith("**Proof tests: 1 of 1 proven.**")
    assert "✅ PROVEN" in body
    assert "def test_ten_units_get_the_ten_percent_tier" in body  # the test is attached
    assert "fails on the PR head" in body and "passes on the base" in body
    assert a.proof["state"] == "done" and a.proof["proven"] == 1
    assert "Proof tests finished: 1 of 1 proven." in a.summary


def test_b_money_guard_says_high_on_the_exact_lines(run) -> None:
    b = run[0]["b"]
    anchors = sorted((c.path, c.line) for c in b.inline)
    assert anchors == [
        ("alembic/versions/0002_drop_legacy_wallet.py", 13),
        ("shop/payments/razorpay_webhook.py", 10),
        ("shop/payments/razorpay_webhook.py", 10),
    ]
    assert "**Money/data risk: HIGH**" in b.summary
    assert "Migration drops a column" in b.bodies
    assert "no idempotency" in b.bodies
    assert "ido.money.webhook-no-idempotency" in b.bodies
    assert b.check and b.check["conclusion"] == "failure"
    assert b.check["output"]["title"].startswith("Ido: 3 issues, ")


def test_c_clean_pr_is_one_line_and_a_receipt(run) -> None:
    c = run[0]["c"]
    assert c.inline == []
    lines = c.summary.splitlines()
    assert lines[0] == "✅ Ido found nothing worth your time in this PR."
    # a harmless rename + docs PR: the money guard says NONE, not LOW
    assert "**Money/data risk: NONE**" in c.summary
    m = RECEIPT_RE.match(lines[-1])
    assert m and m.group(1) == "0"
    assert c.check and (c.check["conclusion"], c.check["output"]["title"]) == (
        "success",
        "Ido: no issues",
    )


def test_d_production_error_becomes_a_proven_fix_pr(run) -> None:
    d = run[0]["d"]
    assert d.fix_pr is not None
    assert d.fix_pr["title"].startswith("Ido prod fix: ZeroDivisionError in shop/reports.py")
    assert d.fix_pr["head"].startswith("ido/fix/prod-") and d.fix_pr["base"] == "main"
    assert "`shop/reports.py:11` in `average_order_value`" in d.fix_pr["body"]
    if JAIL_PROBLEM:
        pytest.skip(f"sandbox unavailable here: {JAIL_PROBLEM}")
    assert d.proof["failed_before"] and d.proof["passed_after"], d.proof
    assert d.proof["existing_tests"] == "passed"
    assert "Confidence 1.00" in d.fix_pr["body"] and "BLOCKS" not in d.fix_pr["body"]
    assert d.merge is not None and d.incident_status == "merged"
    assert "Ido auto-merged this fix" in d.evidence_comment
    assert "open the revert PR" in d.evidence_comment


def test_transcript_matches_the_committed_expected_outputs(run) -> None:
    if JAIL_PROBLEM:
        pytest.skip(f"sandbox unavailable here, the proofs differ: {JAIL_PROBLEM}")
    expected = demo_day.examples_dir() / "expected"
    for key, result in run[0].items():
        want = (expected / f"{key}.md").read_text(encoding="utf-8").rstrip("\n")
        assert demo_day.normalize(demo_day.render(result)) == want, (
            f"examples/demo-day/expected/{key}.md is stale: check the change, then "
            "`uv run ido demo-day --write-expected`"
        )


def test_the_callers_ido_settings_are_set_aside_and_restored(monkeypatch) -> None:
    import os

    monkeypatch.setenv("IDO_PROOF_SANDBOX", "docker")  # would change the proofs
    seen: dict = {}
    with demo_day.offline_env(Path(os.getcwd())):
        seen["sandbox"] = os.environ.get("IDO_PROOF_SANDBOX")
        seen["proof"] = os.environ.get("IDO_PROOF_ENABLED")
    assert seen == {"sandbox": None, "proof": "true"}
    assert os.environ["IDO_PROOF_SANDBOX"] == "docker"
    assert os.environ.get("IDO_PROOF_ENABLED") != "true"


def test_the_run_leaves_the_environment_as_it_was(run) -> None:
    from ido.core.config import get_settings

    get_settings.cache_clear()
    s = get_settings()
    # the conftest's test settings, not the demo's switches
    assert not s.moneyguard_enabled and not s.check_run_enabled and not s.prodfix_enabled


class TestCli:
    def test_live_runs_nothing(self, capsys, monkeypatch) -> None:
        monkeypatch.setattr(demo_day, "run_demo_day", lambda *a, **k: pytest.fail("ran"))
        assert demo_day.main(["--live"]) == 2
        assert "docs/DEMO_DAY_RUNBOOK.md" in capsys.readouterr().out

    def test_unknown_scenario(self, capsys, monkeypatch) -> None:
        monkeypatch.setattr(demo_day, "run_demo_day", lambda *a, **k: pytest.fail("ran"))
        assert demo_day.main(["--only", "a,z"]) == 2
        assert "unknown scenario(s): z" in capsys.readouterr().out

    def test_ido_demo_day_subcommand_is_registered(self, monkeypatch) -> None:
        import sys

        from ido import cli

        seen: dict = {}
        monkeypatch.setattr(sys, "argv", ["ido", "demo-day", "--only", "c", "--check"])
        monkeypatch.setattr("ido.demo.demo_day.run_cli", lambda args: seen.update(vars(args)) or 0)
        cli.main()
        assert seen["only"] == "c" and seen["check"] is True

    def test_check_reports_a_stale_expected_file(self, tmp_path: Path, monkeypatch) -> None:
        (tmp_path / "expected").mkdir()
        (tmp_path / "expected" / "c.md").write_text("stale\n", encoding="utf-8")
        result = demo_day.ScenarioResult(key="c", title="t", summary="s")
        monkeypatch.setattr(demo_day, "examples_dir", lambda: tmp_path)
        monkeypatch.setattr(demo_day, "run_demo_day", lambda only: [result])
        assert demo_day.main(["--only", "c", "--check"]) == 1
        assert demo_day.main(["--only", "c"]) == 0


def test_normalize_numbers_ids_and_blanks_timings() -> None:
    text = (
        "`F-KTJ3D` and F-ABCDE, again F-KTJ3D; test_ido_proof_f_ktj3d.py; "
        "PF-GWAKD on ido/fix/prod-pf-gwakd; took 1.2 s · 3s*"
    )
    assert demo_day.normalize(text) == (
        "`F-ID001` and F-ID002, again F-ID001; test_ido_proof_f_id001.py; "
        "PF-ID001 on ido/fix/prod-pf-id001; took <t> s · <t>s*"
    )


def test_patches_apply_to_the_sample_repo() -> None:
    ex = demo_day.examples_dir()
    base = demo_day._read_tree(ex / "repo")  # noqa: SLF001
    for name in demo_day.PATCHES.values():
        head = demo_day.apply_patch(base, (ex / "prs" / name).read_text(encoding="utf-8"))
        assert head != base

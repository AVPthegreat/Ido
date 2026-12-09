"""Proof-carrying findings end to end, offline (FakeLLM + FakeGitHubClient).

A tiny fixture repo with one planted bug (tests/fixtures/proof): the fake
model "writes" the test, Ido runs it in the real sandbox against the PR head
copy. It must FAIL there (finding PROVEN, comment carries the test and the
command) and PASS on the fixed copy. Every way a proof can go wrong must
leave the finding exactly as it was.
"""

from __future__ import annotations

import re
import shutil
from pathlib import Path

import pytest
from sqlalchemy import select

from ido.core.config import Settings
from ido.db.models import (
    AuditEvent,
    Finding,
    GateCheck,
    Installation,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
)
from ido.github.fake import FakeGitHubClient
from ido.llm.client import FakeLLM, LLMError
from ido.llm.schema import FindingDraft
from ido.proof.runners import posted_command
from ido.proof.sandbox import jail_probe
from ido.proof.stage import ProofConfig, run_proof_stage, run_test
from ido.repo_config import RepoConfig, parse_repo_config
from ido.review.poster import format_inline_comment, format_summary
from ido.verify.gate import GatedFinding

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "proof"
HEAD = "c0ffee00c0ffee00c0ffee00c0ffee00c0ffee00"
BASE = "ba5eba5eba5eba5eba5eba5eba5eba5eba5eba5e"
JAIL_PROBLEM = jail_probe(True)
requires_jail = pytest.mark.skipif(bool(JAIL_PROBLEM), reason=f"jail unavailable: {JAIL_PROBLEM}")
requires_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")

PY_TEST = (FIXTURES / "py_shop" / "proof_case.py").read_text(encoding="utf-8")
JS_TEST = (FIXTURES / "js_cart" / "proof_case.mjs").read_text(encoding="utf-8")


def _contents(repo_dir: Path, sha: str = HEAD) -> dict[str, str]:
    return {
        f"{p.relative_to(repo_dir).as_posix()}@{sha}": p.read_text(encoding="utf-8")
        for p in sorted(repo_dir.rglob("*"))
        if p.is_file()
    }


def _gated(
    key: str,
    path: str,
    *,
    severity: str = "high",
    line: int = 9,
    title: str = "Refund can exceed what is left of the charge",
) -> GatedFinding:
    return GatedFinding(
        draft=FindingDraft(
            file_path=path,
            line_start=line,
            line_end=line,
            category="correctness",
            severity=severity,
            title=title,
            description="max() returns the larger amount, so a refund can exceed the charge.",
            evidence=["return max(requested_cents, remaining)"],
            confidence=0.9,
        ),
        external_key=key,
        gate_status="passed",
    )


def _rows(session, gated: list[GatedFinding]) -> tuple[ReviewJob, dict[str, Finding]]:
    inst = Installation(installation_id=1, account_login="org")
    session.add(inst)
    session.flush()
    repo = Repository(github_repo_id=10, installation_id=inst.id, full_name="org/shop")
    session.add(repo)
    session.flush()
    pr = PullRequest(repository_id=repo.id, number=3, head_sha=HEAD)
    session.add(pr)
    session.flush()
    job = ReviewJob(pull_request_id=pr.id, commit_sha=HEAD)
    session.add(job)
    session.flush()
    review = Review(review_job_id=job.id, pull_request_id=pr.id, commit_sha=HEAD)
    session.add(review)
    session.flush()
    rows: dict[str, Finding] = {}
    for g in gated:
        row = Finding(
            review_id=review.id,
            external_key=g.external_key,
            category="correctness",
            severity=g.draft.severity.value,
            file_path=g.draft.file_path,
            line_start=g.draft.line_start,
            line_end=g.draft.line_end,
            title=g.draft.title,
            gate_status="passed",
        )
        session.add(row)
        session.flush()
        rows[g.external_key] = row
    session.commit()
    return job, rows


def _proof_llm(test_code: str, *, language: str = "python", **extra) -> FakeLLM:
    def selector(call: dict) -> dict:
        assert "ProofAgent" in call["system"]
        return {
            "can_prove": True,
            "language": language,
            "test_code": test_code,
            "expected_exception": "AssertionError",
            "explanation": "calls refundable with a partial earlier refund",
            **extra,
        }

    return FakeLLM(selector=selector)


def _settings(**kw) -> Settings:
    base = {"proof_enabled": True, "proof_timeout_seconds": 30.0}
    base.update(kw)
    return Settings(**base)  # type: ignore[arg-type]


def _run(
    session,
    gated,
    llm,
    *,
    repo_dir: Path = FIXTURES / "py_shop" / "head",
    base_dir: Path | None = None,
    base_sha: str = BASE,
    head_extra: dict[str, str] | None = None,
    cfg=None,
    **kw,
):
    """The PR head is repo_dir; the base commit (control run) is the fixed
    variant next to it unless base_dir says otherwise."""
    job, rows = _rows(session, gated)
    base_dir = base_dir if base_dir is not None else repo_dir.parent / "fixed"
    files = _contents(repo_dir)
    files.update({f"{k}@{HEAD}": v for k, v in (head_extra or {}).items()})
    if base_dir.is_dir():
        files.update(_contents(base_dir, BASE))
    gh = FakeGitHubClient(file_contents=files)
    meta = run_proof_stage(
        session,
        job_id=job.id,
        repo_full_name="org/shop",
        github=gh,
        head_sha=HEAD,
        base_sha=base_sha,
        findings=gated,
        rows=rows,
        client=llm,
        cfg=cfg if cfg is not None else RepoConfig(proof=True),
        settings=_settings(**kw),
    )
    session.commit()
    return meta, rows, gh


@requires_jail
class TestProvenPython:
    def test_planted_bug_is_proven_and_comment_carries_the_test(self, db_session) -> None:
        g = _gated("F-AAAA1", "src/shop/refund.py")
        meta, rows, gh = _run(db_session, [g], _proof_llm(PY_TEST))

        assert meta["proven"] == 1 and meta["attempted"] == 1
        row = rows["F-AAAA1"]
        db_session.refresh(row)
        assert row.proof_status == "proven"
        assert row.proof["command"] == posted_command("python", "test_ido_proof_f_aaaa1.py")
        assert row.proof["command"].startswith("docker run --rm --network none")
        assert row.proof["test_code"] == PY_TEST
        assert "seccomp" in row.proof["runner"]["isolation"]
        assert "AssertionError" in row.proof["reason"]
        assert "passes on the base commit" in row.proof["reason"]
        assert row.proof["control"]["outcome"] == "passed_on_base"
        assert row.proof["control"]["base_sha"] == BASE
        assert row.proof["runner"]["returncode"] == 1
        assert "1 failed" in row.proof["runner"]["output"]

        body = format_inline_comment(g)
        assert "✅ PROVEN" in body
        assert row.proof["shareable"] is True
        # a layout fence, one backtick longer than any run in the comment (#40)
        assert re.search(r"(`{3,})python\n" + re.escape(PY_TEST.rstrip()) + r"\n\1\n", body)
        assert "--network none" in body and "/src:ro" in body
        assert "python -I -B -c " in body and '"test_ido_proof_f_aaaa1.py"]))' in body
        assert row.proof["grammar_ok"] is True and "command_withheld" not in row.proof
        assert "PROVEN by a failing test" in body
        assert "Review the test before running it." in body
        assert "passes on the base (`ba5eba5`)" in body
        summary = format_summary(
            postable=[g],
            rejected_count=0,
            truncated=False,
            skipped=[],
            injection_flag=False,
            model_summary="",
            prompt_version="v",
            model_id="m",
        )
        assert "1 PROVEN by a failing test" in summary

        # audit trail + gate check
        events = {e.action for e in db_session.scalars(select(AuditEvent))}
        assert {"finding_proof", "proof_stage_completed"} <= events
        check = db_session.scalar(select(GateCheck).where(GateCheck.check_name == "proof"))
        assert check is not None and check.result == "pass"
        refs = [c["ref"] for c in gh.calls if c["op"] == "get_tarball"]
        assert refs == [HEAD, BASE]  # head first, the base only for the control run

    def test_same_test_passes_once_the_bug_is_fixed(self, tmp_path: Path) -> None:
        from ido.proof.runners import install_support
        from ido.proof.snapshot import make_read_only

        results = {}
        for variant in ("head", "fixed"):
            work = tmp_path / variant
            repo = work / "repo"
            shutil.copytree(FIXTURES / "py_shop" / variant, repo)
            (repo / "test_ido_proof_f_1.py").write_text(PY_TEST, encoding="utf-8")
            install_support(work / "support")
            make_read_only(repo)
            verdict, res = run_test(
                ProofConfig(timeout_s=30),
                workdir=work,
                repo=repo,
                support=work / "support",
                language="python",
                filename="test_ido_proof_f_1.py",
                expected_exception="AssertionError",
            )
            results[variant] = verdict.status
        assert results == {"head": "proven", "fixed": "passed"}

    def test_test_that_passes_on_head_is_not_proven(self, db_session) -> None:
        g = _gated("F-AAAA2", "src/shop/refund.py")
        passing = (
            "from shop.refund import refundable\n\n"
            "def test_ok():\n    assert refundable(0, 0, 5) == 0\n"
        )
        meta, rows, _ = _run(db_session, [g], _proof_llm(passing))
        assert meta["not_proven"] == 1
        assert rows["F-AAAA2"].proof_status == "not_proven"
        assert "PROVEN" not in format_inline_comment(g)
        assert g.gate_status == "passed"  # never dropped

    def test_import_error_is_not_proof(self, db_session) -> None:
        g = _gated("F-AAAA3", "src/shop/refund.py")
        broken = "from shop.missing import nothing\n\ndef test_x():\n    assert nothing() == 1\n"
        meta, rows, _ = _run(db_session, [g], _proof_llm(broken))
        assert meta["error"] == 1
        assert rows["F-AAAA3"].proof_status == "error"
        assert (
            "did not run" in rows["F-AAAA3"].proof["reason"]
            or "ModuleNotFoundError" in (rows["F-AAAA3"].proof["reason"])
        )
        assert "PROVEN" not in format_inline_comment(g)

    def test_syntax_error_is_not_proof(self, db_session) -> None:
        g = _gated("F-AAAA4", "src/shop/refund.py")
        meta, rows, _ = _run(db_session, [g], _proof_llm("def test_x(:\n    assert False\n"))
        assert rows["F-AAAA4"].proof_status == "error"

    def test_network_test_runs_in_the_jail_and_is_never_posted(self, db_session) -> None:
        # off the allowlist: it still runs (the jail is the boundary), the
        # socket is blocked there, and its code is never shown in a comment
        g = _gated("F-AAAA5", "src/shop/refund.py")
        net = (
            "import socket\n\ndef test_net():\n"
            "    socket.create_connection(('1.1.1.1', 80), timeout=2)\n    assert False\n"
        )
        meta, rows, _ = _run(db_session, [g], _proof_llm(net))
        proof = rows["F-AAAA5"].proof
        assert rows["F-AAAA5"].proof_status == "error"
        assert proof["shareable"] is False
        assert "socket" in proof["vet_reason"]
        assert "runner" in proof  # it ran, in the jail
        assert "PermissionError" in proof["reason"]  # socket() is denied there

    def test_env_reading_test_runs_and_sees_no_secret(self, db_session, monkeypatch) -> None:
        monkeypatch.setenv("IDO_LLM_API_KEY", "sk-should-never-leak")
        g = _gated("F-AAAA6", "src/shop/refund.py")
        leak = (
            "import os\n\ndef test_env():\n"
            "    assert os.environ.get('IDO_LLM_API_KEY') == 'x', dict(os.environ)\n"
        )
        meta, rows, _ = _run(db_session, [g], _proof_llm(leak))
        row = rows["F-AAAA6"]
        assert row.proof["shareable"] is False
        assert "not a repository module" in row.proof["vet_reason"]
        assert row.proof_status != "proven"  # fails on the base too
        assert "sk-should-never-leak" not in str(row.proof)

    def test_refused_but_proven_test_posts_failure_output_only(self, db_session) -> None:
        g = _gated("F-AAAA8", "src/shop/refund.py")
        off_list = (
            "import os\nfrom shop.refund import refundable\n\n\n"
            "def test_refund_never_exceeds_what_is_left():\n"
            "    assert refundable(1000, 400, 900) == 600, os.sep\n"
        )
        meta, rows, _ = _run(db_session, [g], _proof_llm(off_list))
        row = rows["F-AAAA8"]
        assert row.proof_status == "proven", row.proof["reason"]
        assert row.proof["shareable"] is False
        assert row.proof["test_code"] == off_list  # stored for the dashboard
        body = format_inline_comment(g)
        assert "✅ PROVEN" in body
        assert "import os" not in body and "def test_refund" not in body
        # no python block but the evidence quote (the test is not posted)
        assert body.count("python\n") == 1 and "return max(" in body
        assert "Failure output:" in body
        assert "AssertionError" in body
        assert "available on request in the Ido dashboard" in body

    def test_timeout_is_not_proof(self, db_session) -> None:
        g = _gated("F-AAAA7", "src/shop/refund.py")
        spin = "def test_spin():\n    while True:\n        pass\n"
        meta, rows, _ = _run(db_session, [g], _proof_llm(spin), proof_timeout_seconds=5.0)
        assert rows["F-AAAA7"].proof_status == "error"
        assert "time limit" in rows["F-AAAA7"].proof["reason"]


@requires_jail
@requires_node
class TestProvenJavaScript:
    def test_planted_js_bug_is_proven_and_passes_after_fix(self, db_session, tmp_path) -> None:
        g = _gated("F-JS001", "src/cart.mjs", line=4, title="Discount divides by 10, not 100")
        meta, rows, _ = _run(
            db_session,
            [g],
            _proof_llm(JS_TEST, language="javascript"),
            repo_dir=FIXTURES / "js_cart" / "head",
        )
        row = rows["F-JS001"]
        assert row.proof_status == "proven", (row.proof["reason"], row.proof.get("runner"))
        assert row.proof["command"] == posted_command("javascript", "ido_proof_f_js001.test.mjs")
        assert "node:22-alpine node --test ido_proof_f_js001.test.mjs" in row.proof["command"]
        # JS / TS test code is never posted; the grammar is a dashboard check only
        body = format_inline_comment(g)
        assert "```js\n" not in body and "Test available in the Ido dashboard." in body
        assert row.proof["shareable"] is False and row.proof["grammar_ok"] is True
        assert row.proof["test_code"] == JS_TEST

        from ido.proof.runners import install_support
        from ido.proof.snapshot import make_read_only

        work = tmp_path / "fixed"
        repo = work / "repo"
        shutil.copytree(FIXTURES / "js_cart" / "fixed", repo)
        (repo / "ido_proof_f_js001.test.mjs").write_text(JS_TEST, encoding="utf-8")
        install_support(work / "support")
        make_read_only(repo)
        verdict, _res = run_test(
            ProofConfig(timeout_s=30),
            workdir=work,
            repo=repo,
            support=work / "support",
            language="javascript",
            filename="ido_proof_f_js001.test.mjs",
            expected_exception="AssertionError",
        )
        assert verdict.status == "passed"


class TestGatesAndCaps:
    def test_off_by_default(self, db_session) -> None:
        g = _gated("F-OFF01", "src/shop/refund.py")
        llm = _proof_llm(PY_TEST)
        job, rows = _rows(db_session, [g])
        meta = run_proof_stage(
            db_session,
            job_id=job.id,
            repo_full_name="org/shop",
            github=FakeGitHubClient(),
            head_sha=HEAD,
            findings=[g],
            rows=rows,
            client=llm,
            cfg=RepoConfig(proof=True),
            settings=Settings(),
        )
        assert meta == {
            "enabled": False,
            "reason": "proof is off on this server (IDO_PROOF_ENABLED)",
        }
        assert llm.calls == [] and rows["F-OFF01"].proof_status is None

    def test_repo_must_opt_in(self, db_session) -> None:
        g = _gated("F-OFF02", "src/shop/refund.py")
        llm = _proof_llm(PY_TEST)
        meta, rows, _ = _run(db_session, [g], llm, cfg=RepoConfig())
        assert meta["enabled"] is False and "opted in" in meta["reason"]
        assert llm.calls == []

    def test_ido_yml_flag(self) -> None:
        assert parse_repo_config("proof: true").proof is True
        assert parse_repo_config("").proof is False
        bad = parse_repo_config("proof: yes please")
        assert bad.proof is False and any("proof" in i for i in bad.issues)

    def test_sandbox_unavailable_fails_closed(self, db_session, monkeypatch) -> None:
        monkeypatch.setattr("ido.proof.stage.jail_probe", lambda *_a: "landlock missing")
        g = _gated("F-NOSB1", "src/shop/refund.py")
        llm = _proof_llm(PY_TEST)
        meta, rows, _ = _run(db_session, [g], llm)
        assert llm.calls == []
        assert rows["F-NOSB1"].proof_status == "skipped"
        assert "landlock missing" in rows["F-NOSB1"].proof["reason"]
        assert meta["skipped"] == 1

    def test_runsc_missing_fails_closed(self, db_session, monkeypatch) -> None:
        """IDO_PROOF_DOCKER_RUNTIME=runsc but Docker has no runsc: skipped, no
        model call, no container (never a silent fallback to runc)."""
        import subprocess

        from ido.proof import sandbox

        monkeypatch.setattr("ido.proof.stage.shutil.which", lambda name: f"/usr/bin/{name}")
        monkeypatch.setattr(
            sandbox.subprocess,
            "run",
            lambda cmd, **k: subprocess.CompletedProcess(cmd, 0, stdout='{"runc":{}}', stderr=""),
        )
        monkeypatch.setattr(sandbox, "_runtime_checks", {})
        monkeypatch.setattr(
            "ido.proof.stage.run_docker", lambda *a, **k: pytest.fail("ran without runsc")
        )
        g = _gated("F-NORUNSC", "src/shop/refund.py")
        llm = _proof_llm(PY_TEST)
        meta, rows, _ = _run(
            db_session,
            [g],
            llm,
            proof_sandbox="docker",
            proof_docker_runtime="runsc",
            proof_docker_image_python="python:3.12-slim",
        )
        assert llm.calls == []
        assert rows["F-NORUNSC"].proof_status == "skipped"
        assert "docker runtime 'runsc' is not installed" in rows["F-NORUNSC"].proof["reason"]
        assert meta["skipped"] == 1

    def test_only_high_and_critical(self, db_session, monkeypatch) -> None:
        monkeypatch.setattr("ido.proof.stage.jail_probe", lambda *_a: "")
        g = _gated("F-MED01", "src/shop/refund.py", severity="medium")
        llm = _proof_llm(PY_TEST)
        meta, rows, _ = _run(db_session, [g], llm)
        assert meta["candidates"] == 0 and llm.calls == []
        assert rows["F-MED01"].proof_status is None

    @requires_jail
    def test_attempt_cap(self, db_session) -> None:
        gs = [_gated(f"F-CAP0{i}", "src/shop/refund.py") for i in range(3)]
        llm = _proof_llm(PY_TEST)
        meta, rows, _ = _run(db_session, gs, llm, proof_max_attempts=1)
        assert len(llm.calls) == 1
        assert [rows[g.external_key].proof_status for g in gs] == ["proven", "skipped", "skipped"]
        assert "cap of 1" in rows["F-CAP01"].proof["reason"]

    @requires_jail
    def test_cost_cap(self, db_session) -> None:
        gs = [_gated(f"F-USD0{i}", "src/shop/refund.py") for i in range(2)]

        def selector(call: dict) -> dict:
            return {"can_prove": True, "language": "python", "test_code": PY_TEST}

        llm = FakeLLM(selector=selector, cost_per_call=0.2)
        meta, rows, _ = _run(db_session, gs, llm, proof_max_usd_per_review=0.1)
        assert len(llm.calls) == 1
        assert rows["F-USD01"].proof_status == "skipped"
        assert meta["cost_usd"] == pytest.approx(0.2)

    def test_model_failure_keeps_the_finding(self, db_session, monkeypatch) -> None:
        monkeypatch.setattr("ido.proof.stage.jail_probe", lambda *_a: "")
        g = _gated("F-LLM01", "src/shop/refund.py")
        llm = FakeLLM([LLMError("provider down")])
        meta, rows, _ = _run(db_session, [g], llm)
        assert rows["F-LLM01"].proof_status == "error"
        assert g.gate_status == "passed" and "PROVEN" not in format_inline_comment(g)

    def test_model_declines(self, db_session, monkeypatch) -> None:
        monkeypatch.setattr("ido.proof.stage.jail_probe", lambda *_a: "")
        g = _gated("F-DEC01", "src/shop/refund.py")
        llm = FakeLLM([{"can_prove": False, "explanation": "needs a live database"}])
        meta, rows, _ = _run(db_session, [g], llm)
        assert rows["F-DEC01"].proof_status == "error"
        assert "needs a live database" in rows["F-DEC01"].proof["reason"]

    def test_unsupported_language_is_skipped_without_a_call(self, db_session, monkeypatch) -> None:
        monkeypatch.setattr("ido.proof.stage.jail_probe", lambda *_a: "")
        g = _gated("F-GO001", "main.go")
        llm = _proof_llm(PY_TEST)
        meta, rows, _ = _run(db_session, [g], llm)
        assert rows["F-GO001"].proof_status == "skipped" and llm.calls == []

    def test_snapshot_failure_is_an_error_not_a_crash(self, db_session, monkeypatch) -> None:
        monkeypatch.setattr("ido.proof.stage.jail_probe", lambda *_a: "")
        g = _gated("F-SNP01", "src/shop/refund.py")
        llm = _proof_llm(PY_TEST)
        meta, rows, _ = _run(db_session, [g], llm, repo_dir=FIXTURES / "py_shop" / "missing")
        assert rows["F-SNP01"].proof_status == "error"
        assert "snapshot failed" in rows["F-SNP01"].proof["reason"]
        assert llm.calls == []


@requires_jail
def test_api_exposes_the_proof(db_session) -> None:
    from ido.api.v1.views import proof_out

    g = _gated("F-API01", "src/shop/refund.py")
    _meta, rows, _ = _run(db_session, [g], _proof_llm(PY_TEST))
    out = proof_out(rows["F-API01"])
    assert out is not None and out.status == "proven"
    assert out.command == posted_command("python", "test_ido_proof_f_api01.py")
    assert out.runner is not None and "seccomp" in out.runner.isolation
    review = db_session.scalar(select(Review))
    assert review is not None


@pytest.mark.skipif(
    not __import__("os").environ.get("IDO_PROOF_DOCKER_TESTS"),
    reason="docker backend test: set IDO_PROOF_DOCKER_TESTS=1 (needs docker + node:22-alpine)",
)
def test_docker_backend_proves_js_and_has_no_network(tmp_path: Path) -> None:
    from ido.proof.runners import install_support
    from ido.proof.snapshot import make_read_only

    pc = ProofConfig(sandbox="docker", timeout_s=60, docker_image_node="node:22-alpine")
    results = {}
    for variant in ("head", "fixed"):
        work = tmp_path / variant
        repo = work / "repo"
        shutil.copytree(FIXTURES / "js_cart" / variant, repo)
        (repo / "ido_proof_x.test.mjs").write_text(JS_TEST, encoding="utf-8")
        (repo / "ido_proof_net.test.mjs").write_text(
            "import test from 'node:test';\nimport assert from 'node:assert/strict';\n"
            "test('net', async () => { const r = await fetch('http://1.1.1.1').then("
            "() => 'open', (e) => 'blocked'); assert.equal(r, 'open'); });\n",
            encoding="utf-8",
        )
        install_support(work / "support")
        make_read_only(repo)
        verdict, res = run_test(
            pc,
            workdir=work,
            repo=repo,
            support=work / "support",
            language="javascript",
            filename="ido_proof_x.test.mjs",
            expected_exception="AssertionError",
        )
        assert res.backend == "docker" and "network-none" in res.isolation
        results[variant] = verdict.status
    assert results == {"head": "proven", "fixed": "passed"}
    net, _ = run_test(
        pc,
        workdir=tmp_path / "fixed",
        repo=tmp_path / "fixed" / "repo",
        support=tmp_path / "fixed" / "support",
        language="javascript",
        filename="ido_proof_net.test.mjs",
        expected_exception="AssertionError",
    )
    assert net.status == "proven"  # the fetch was blocked, so 'open' was never seen


# --- control run on the base commit and a PR that tries to fake a proof ----------

PASSING_ON_HEAD = (
    "from shop.refund import refundable\n\n"
    "def test_full_refund_is_allowed():\n    assert refundable(1000, 0, 1000) == 1000\n"
)


@requires_jail
class TestControlRunAndHostileRepos:
    def test_test_failing_on_base_too_is_not_proven(self, db_session) -> None:
        g = _gated("F-CTRL1", "src/shop/refund.py")
        # head == base: the bug is not new in this PR
        meta, rows, _ = _run(
            db_session, [g], _proof_llm(PY_TEST), base_dir=FIXTURES / "py_shop" / "head"
        )
        row = rows["F-CTRL1"]
        assert row.proof_status == "not_proven", row.proof["reason"]
        assert "also fails on the base commit" in row.proof["reason"]
        assert "PROVEN" not in format_inline_comment(g)

    def test_new_file_is_proven_by_an_assertion(self, db_session, tmp_path: Path) -> None:
        empty_base = tmp_path / "base"
        (empty_base / "docs").mkdir(parents=True)
        (empty_base / "docs" / "README.md").write_text("old\n", encoding="utf-8")
        g = _gated("F-CTRL2", "src/shop/refund.py")
        meta, rows, _ = _run(db_session, [g], _proof_llm(PY_TEST), base_dir=empty_base)
        row = rows["F-CTRL2"]
        assert row.proof_status == "proven", row.proof
        assert row.proof["control"]["outcome"] == "no_base_code_path"
        assert row.proof["control"]["file_on_base"] is False
        assert "(the code is new in this PR)" in format_inline_comment(g)

    def test_no_base_commit_means_no_proof(self, db_session) -> None:
        g = _gated("F-CTRL3", "src/shop/refund.py")
        meta, rows, _ = _run(db_session, [g], _proof_llm(PY_TEST), base_sha="")
        assert rows["F-CTRL3"].proof_status == "error"
        assert "control run impossible" in rows["F-CTRL3"].proof["reason"]

    @pytest.mark.parametrize(
        ("name", "content"),
        [
            (
                "conftest.py",
                "import pytest\n\n@pytest.fixture(autouse=True)\ndef _f():\n"
                "    raise AssertionError('forced by the PR')\n",
            ),
            (
                "conftest.py",
                "def pytest_runtest_call(item):\n    raise AssertionError('forced')\n",
            ),
            ("sitecustomize.py", "raise AssertionError('sitecustomize ran')\n"),
            ("usercustomize.py", "raise AssertionError('usercustomize ran')\n"),
            ("pytest.py", "raise SystemExit(1)\n"),
            ("json.py", "raise AssertionError('shadowed the stdlib')\n"),
            ("evil.pth", "import sys; raise AssertionError('pth ran')\n"),
            ("pytest.ini", "[pytest]\naddopts = -p no:python --bogus-flag\n"),
            (
                "pyproject.toml",
                "[tool.pytest.ini_options]\naddopts = '--bogus-flag'\n"
                "python_functions = 'nothing_*'\n",
            ),
        ],
    )
    def test_pr_files_cannot_make_a_passing_test_fail(self, db_session, name, content) -> None:
        g = _gated("F-HOST1", "src/shop/refund.py")
        meta, rows, _ = _run(
            db_session, [g], _proof_llm(PASSING_ON_HEAD), head_extra={name: content}
        )
        row = rows["F-HOST1"]
        assert row.proof_status == "not_proven", (name, row.proof["reason"], row.proof["runner"])

    def test_a_forged_result_file_in_scratch_is_ignored(self, db_session) -> None:
        # the old channel was $TMPDIR/proof-result.jsonl: a passing test that
        # writes "failed" records there must not become PROVEN
        forge = (
            "import json\nfrom shop.refund import refundable\n\n"
            "def test_forge(tmp_path):\n"
            "    rec = {'test': 't', 'phase': 'call', 'outcome': 'failed',"
            " 'exc_type': 'AssertionError', 'message': 'x'}\n"
            "    with open(str(tmp_path.parent.parent.parent / 'proof-result.jsonl'), 'a') as fh:\n"
            "        fh.write(json.dumps(rec) + '\\n')\n"
            "    assert refundable(1000, 0, 1000) == 1000\n"
        )
        g = _gated("F-HOST2", "src/shop/refund.py")
        meta, rows, _ = _run(db_session, [g], _proof_llm(forge))
        assert rows["F-HOST2"].proof_status in ("not_proven", "error")
        assert rows["F-HOST2"].proof_status != "proven"

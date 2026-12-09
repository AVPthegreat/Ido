"""Demo day, offline: the four demo PRs end to end (`ido demo-day`).

The sample repository and the PRs live in ``examples/demo-day/``:

  a  a planted off-by-one (bulk discount tiers) that the proof stage PROVES
     with a test that fails on the PR head and passes on the base
  b  a Razorpay webhook without idempotency + a migration that drops a
     column: the money/data guard says "Money/data risk: HIGH"
  c  a harmless rename + docs PR: one "nothing found" line and the receipt
  d  a production error (ZeroDivisionError on a day with no orders): the
     prodfix flow writes a fix and a regression test, proves both in the
     sandbox, opens the fix PR and (CI green) merges it

What is real: the review pipeline (multi: triage, specialists, G0 gate, G2
verifier, judge), the money guard's line rules, comment rendering and the
render guard, the receipt, the check run, the proof job (the test runs in
Ido's sandbox against the head AND the base), the prodfix diagnosis, sandbox
proof, scoring, gates, PR text and merge decision, storage and audit.

What is canned: every model answer (FakeLLM, no key, no network, no cost)
and GitHub (FakeGitHubClient: every call is recorded, nothing is sent).
Semgrep is switched off so the output is the same on every machine.

``--live`` is documentation only: it prints where the live switch-on steps
are (docs/DEMO_DAY_RUNBOOK.md) and runs nothing.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from unittest import mock

from ido.llm.client import FakeLLM

REPO_NAME = "ido-demo/kirana-shop"
CANNED_MODEL = "canned-demo (offline, no API calls)"
SCENARIOS = ("a", "b", "c", "d")
TITLES = {
    "a": "Cart: table-driven bulk discount tiers",
    "b": "Payments: Razorpay webhook + drop legacy wallet column",
    "c": "Rename orders_on to orders_for_day, document prices",
    "d": "Production error: ZeroDivisionError in shop/reports.py",
}
PATCHES = {
    "a": "a-bulk-discount.patch",
    "b": "b-razorpay-webhook.patch",
    "c": "c-rename-docs.patch",
}
PR_NUMBERS = {"a": 11, "b": 12, "c": 13}
LIVE_NOTE = (
    "--live is not run from this script. The live demo uses the real GitHub App and the "
    "real model on the demo repository only; follow docs/DEMO_DAY_RUNBOOK.md (switch-on "
    "checklist, verification after each step, switch-off)."
)


def examples_dir() -> Path:
    """``examples/demo-day`` of this source checkout."""
    return Path(__file__).resolve().parents[3] / "examples" / "demo-day"


# --- canned model answers ----------------------------------------------------------

OFF_BY_ONE_TITLE = "Bulk discount starts one unit late: 10 units get no discount"
OFF_BY_ONE = {
    "file_path": "shop/cart.py",
    "line_start": 14,
    "line_end": 14,
    "category": "correctness",
    "severity": "high",
    "title": OFF_BY_ONE_TITLE,
    "description": (
        "The docstring and the old code give 10% off from 10 units and 20% from 50. "
        "`qty > min_units` skips the boundary: 10 units get 0% and 50 units get 10%, so "
        "every customer who orders exactly a tier's minimum is overcharged."
    ),
    "evidence": ["        if qty > min_units:"],
    "suggested_fix": "if qty >= min_units:",
    "confidence": 0.93,
}
PROOF_TEST_A = """\
from shop.cart import bulk_discount_percent


def test_ten_units_get_the_ten_percent_tier():
    assert bulk_discount_percent(10) == 10
"""
PROOF_A = {
    "can_prove": True,
    "language": "python",
    "test_code": PROOF_TEST_A,
    "expected_exception": "AssertionError",
    "explanation": "10 units is the first tier's minimum and must get 10% off.",
}
CANNOT_PROVE = {
    "can_prove": False,
    "language": "python",
    "test_code": "",
    "expected_exception": "",
    "explanation": "Needs the web framework and a payment provider; not provable offline.",
}

TRIAGE = {
    "a": {
        "pr_type": "code",
        "risk_areas": ["pricing", "boundaries"],
        "run_specialists": ["correctness", "security"],
        "injection_flag": False,
    },
    "b": {
        "pr_type": "code",
        "risk_areas": ["payments", "schema migration"],
        "run_specialists": ["correctness", "security"],
        "injection_flag": False,
    },
    "c": {"pr_type": "docs", "risk_areas": [], "run_specialists": [], "injection_flag": False},
}
SPECIALIST_FINDINGS: dict[str, dict[str, list[dict]]] = {
    "a": {"correctness": [OFF_BY_ONE]},
    "b": {},
    "c": {},
}
JUDGE_SUMMARY = {
    "a": "One real boundary bug in the new bulk-discount tiers. (Canned demo answer.)",
    "b": "The webhook trusts every delivery and the migration loses data. (Canned demo answer.)",
    "c": "Rename and docs only. (Canned demo answer.)",
}


def review_llm(scenario: str) -> FakeLLM:
    """Canned answers for every stage of one demo PR's review (and its proof job)."""

    def selector(call: dict) -> dict:
        system, user = call["system"], call["user"]
        if "ProofAgent" in system:
            return PROOF_A if f"title: {OFF_BY_ONE_TITLE}" in user else CANNOT_PROVE
        if "TriageAgent" in system:
            return TRIAGE[scenario]
        if "SpecialistAgent" in system:
            m = re.search(r"Ido's (\w+) specialist", system)
            found = SPECIALIST_FINDINGS[scenario].get(m.group(1) if m else "", [])
            return {"findings": found, "injection_flag": False, "summary": f"{len(found)}"}
        if "VerifierAgent" in system:
            n = len(re.findall(r"^### \d+\. ", user, flags=re.MULTILINE))
            return {
                "verdicts": [
                    {
                        "index": i,
                        "verdict": "CONFIRMED",
                        "justification": "Re-derived from the quoted lines; the defect is real.",
                    }
                    for i in range(1, n + 1)
                ]
            }
        if "JudgeAgent" in system:
            keys = re.findall(r"^- (F-[A-Z0-9]+) ", user, flags=re.MULTILINE)
            return {
                "summary": JUDGE_SUMMARY[scenario],
                "decisions": [{"external_key": k, "post": True} for k in keys],
            }
        # single pipeline (IDO_PIPELINE=single): one reviewer answer
        found = [f for group in SPECIALIST_FINDINGS[scenario].values() for f in group]
        return {"findings": found, "injection_flag": False, "summary": JUDGE_SUMMARY[scenario]}

    llm = FakeLLM(selector=selector)
    llm.model = CANNED_MODEL
    return llm


PRODFIX_PATCH = (
    "--- a/shop/reports.py\n"
    "+++ b/shop/reports.py\n"
    "@@ -8,4 +8,6 @@ def orders_on(orders: list[dict], day: str) -> list[dict]:\n"
    " def average_order_value(orders: list[dict]) -> float:\n"
    '     """Average order value in rupees."""\n'
    "+    if not orders:\n"
    "+        return 0.0\n"
    '     total = sum(o["amount"] for o in orders)\n'
    "     return total / len(orders) / 100\n"
)
PRODFIX_TEST_PATH = "tests/test_prodfix_reports.py"
PRODFIX_TEST = (
    "from shop.reports import average_order_value\n"
    "\n"
    "\n"
    "def test_a_day_without_orders_reports_zero():\n"
    "    assert average_order_value([]) == 0.0\n"
)
PRODFIX_FIX = {
    "root_cause": (
        "A day with no orders reaches len(orders) == 0 on line 11 of shop/reports.py "
        "(introduced by PR 7, 'Daily order reports')."
    ),
    "file_path": "shop/reports.py",
    "patch": PRODFIX_PATCH,
    "test_path": PRODFIX_TEST_PATH,
    "test_code": PRODFIX_TEST,
    "confidence": 0.9,
}
PRODFIX_VERDICT = {"agrees": True, "reason": "Guards the empty day that caused the division."}


# --- the sample repository ----------------------------------------------------------


def _read_tree(root: Path) -> dict[str, str]:
    return {
        p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
        for p in sorted(root.rglob("*"))
        if p.is_file() and "__pycache__" not in p.parts
    }


def _sha(label: str) -> str:
    return hashlib.sha1(label.encode("utf-8")).hexdigest()  # noqa: S324 - a fake commit id


def apply_patch(base: dict[str, str], patch_text: str) -> dict[str, str]:
    """The head tree: `base` with the PR patch applied by ``git apply``."""
    with tempfile.TemporaryDirectory(prefix="ido-demo-day-") as tmp:
        root = Path(tmp)
        for path, text in base.items():
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        (root / "pr.patch").write_text(patch_text, encoding="utf-8")
        subprocess.run(
            ["git", "apply", "--whitespace=nowarn", "pr.patch"],
            cwd=root,
            check=True,
            capture_output=True,
            timeout=30,
        )
        (root / "pr.patch").unlink()
        return _read_tree(root)


# --- results ------------------------------------------------------------------------


@dataclass
class Comment:
    path: str
    line: int
    body: str


@dataclass
class ScenarioResult:
    key: str
    title: str
    inline: list[Comment] = field(default_factory=list)
    summary: str = ""
    check: dict | None = None
    proof: dict = field(default_factory=dict)
    timings: dict[str, float] = field(default_factory=dict)
    # prodfix only
    fix_pr: dict | None = None
    merge: dict | None = None
    evidence_comment: str = ""
    incident_status: str = ""
    notes: list[str] = field(default_factory=list)

    @property
    def bodies(self) -> str:
        return "\n".join([c.body for c in self.inline] + [self.summary])


# --- environment --------------------------------------------------------------------


OFFLINE_ENV = {
    "IDO_APP_ENV": "test",
    "IDO_REDIS_URL": "redis://localhost:6399/9",  # never touched: every queue is faked
    "IDO_GITHUB_WEBHOOK_SECRET": "demo-day-offline",
    "IDO_ADMIN_TOKEN": "demo-day-offline",
    "IDO_LLM_MODEL": "canned-demo",
    "IDO_LLM_API_KEY": "",
    "IDO_PIPELINE": "multi",
    "IDO_STATIC_ONLY": "false",
    "IDO_SEMGREP_ENABLED": "false",  # the same output on every machine
    "IDO_CODEQL_ENABLED": "false",
    "IDO_PAUSED": "false",
    # the demo repository's switches (docs/DEMO_DAY_RUNBOOK.md, in this order)
    "IDO_CHECK_RUN_ENABLED": "true",
    "IDO_CHECK_RUN_FAIL_ON": "high",
    "IDO_MONEYGUARD_ENABLED": "true",
    "IDO_PROOF_ENABLED": "true",
    "IDO_PROOF_TIMEOUT_SECONDS": "30",
    "IDO_PRODFIX_ENABLED": "true",
    "IDO_PRODFIX_SECRETS_KEY": "demo-day-offline-not-a-secret-0123456789abcdef",
}


@contextlib.contextmanager
def offline_env(workdir: Path) -> Iterator[None]:
    """Settings for the offline run on a throwaway sqlite file; restored after."""
    from ido.core.config import get_settings
    from ido.db import session as db_session

    env = {**OFFLINE_ENV, "IDO_DATABASE_URL": f"sqlite:///{workdir / 'demo-day.db'}"}
    # every IDO_* setting of the caller's shell is set aside: only the demo's own apply
    keys = set(env) | {k for k in os.environ if k.startswith("IDO_")}
    saved = {k: os.environ.get(k) for k in keys}
    for k in keys - set(env):
        os.environ.pop(k, None)
    os.environ.update(env)

    def reset() -> None:
        get_settings.cache_clear()
        db_session._engine = None  # noqa: SLF001 - rebind to this run's database
        db_session._session_factory = None  # noqa: SLF001
        from ido.review import content_cache, repo_context

        content_cache.clear()
        repo_context.clear_caches()

    # run from the throwaway directory: a .env where the command is started
    # (an operator's deploy directory) must never reach the offline run
    cwd = Path.cwd()
    os.chdir(workdir)
    reset()
    try:
        yield
    finally:
        os.chdir(cwd)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        reset()


def _fresh_session():  # noqa: ANN202 - a SQLAlchemy Session
    import ido.db.models  # noqa: F401 - register every table
    import ido.db.models_prodfix  # noqa: F401
    from ido.db.base import Base
    from ido.db.session import get_engine, get_session_factory

    Base.metadata.drop_all(get_engine())
    Base.metadata.create_all(get_engine())
    return get_session_factory()()


def _seed(session, number: int, head_sha: str):  # noqa: ANN001, ANN202
    from ido.db.models import Installation, PullRequest, Repository, ReviewJob

    inst = Installation(installation_id=1, account_login="ido-demo", account_type="Organization")
    session.add(inst)
    session.flush()
    repo = Repository(
        github_repo_id=10, installation_id=inst.id, full_name=REPO_NAME, default_branch="main"
    )
    session.add(repo)
    session.flush()
    pr = PullRequest(repository_id=repo.id, number=number, head_sha=head_sha)
    session.add(pr)
    session.flush()
    job = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha=head_sha)
    session.add(job)
    session.commit()
    return job, pr, repo


# --- PRs a, b, c: the review ---------------------------------------------------------


def run_review_scenario(key: str, ex_dir: Path, clock: Callable[[], float]) -> ScenarioResult:
    from ido.github.fake import FakeGitHubClient
    from ido.proof import jobs as proof_jobs
    from ido.repo_config import parse_repo_config
    from ido.review.local import split_diff
    from ido.review.pipeline import run_pipeline

    base = _read_tree(ex_dir / "repo")
    patch_text = (ex_dir / "prs" / PATCHES[key]).read_text(encoding="utf-8")
    head = apply_patch(base, patch_text)
    base_sha, head_sha = _sha("kirana-shop main"), _sha(f"kirana-shop pr {key}\n{patch_text}")
    contents = {f"{p}@{base_sha}": t for p, t in base.items()}
    contents.update({f"{p}@{head_sha}": t for p, t in head.items()})
    pull = {
        "number": PR_NUMBERS[key],
        "title": TITLES[key],
        "body": "",
        "state": "open",
        "head": {"sha": head_sha, "ref": f"demo/{key}"},
        "base": {"sha": base_sha, "ref": "main"},
    }
    gh = FakeGitHubClient(pull=pull, files=split_diff(patch_text), file_contents=contents)
    llm = review_llm(key)
    result = ScenarioResult(key=key, title=TITLES[key])
    from ido.proof.sandbox import jail_probe

    problem = jail_probe(True)
    if problem:
        result.notes.append(f"proof sandbox unavailable ({problem}): findings post unproven")

    session = _fresh_session()
    queued: list[str] = []
    proof_jobs.set_enqueuer(queued.append)
    try:
        job, pr, repo = _seed(session, PR_NUMBERS[key], head_sha)
        t0 = clock()
        outcome = run_pipeline(
            session,
            job=job,
            pull_request=pr,
            repository=repo,
            llm=llm,
            github=gh,
            # in production this is read from .ido.yml on the default branch
            repo_config=parse_repo_config(base.get(".ido.yml")),
        )
        result.timings["review_posted_s"] = clock() - t0
        if not outcome.posted:
            result.notes.append("the review was NOT posted")
        for review_id in queued:
            t1 = clock()
            result.proof = proof_jobs.run_proof_job_with(
                session, review_id=review_id, github=gh, client=llm
            )
            result.timings["proof_job_s"] = clock() - t1
        result.timings["total_s"] = clock() - t0
    finally:
        proof_jobs.set_enqueuer(None)
        session.close()

    # what the PR shows NOW (after the proof job's edits)
    for comments in gh.review_comments.values():
        result.inline += [Comment(c["path"], int(c["line"]), c["body"]) for c in comments]
    result.summary = next(iter(gh.review_bodies.values()), "")
    # the check run as GitHub shows it NOW (after the proof job's edit)
    result.check = next(iter(gh.check_runs_created.values()), None)
    return result


def demo_github_class() -> type:
    """FakeGitHubClient whose new commits and merges get 40-hex ids, so the
    transcript reads like GitHub (the fake's own ids are descriptive labels)."""
    from ido.github.fake import FakeGitHubClient

    class DemoGitHub(FakeGitHubClient):
        def create_commit(
            self, repo_full_name: str, *, message: str, tree: str, parents: list[str]
        ) -> dict:
            super().create_commit(repo_full_name, message=message, tree=tree, parents=parents)
            return {"sha": _sha(f"commit:{tree}")}

        def merge_pull(
            self,
            repo_full_name: str,
            number: int,
            *,
            sha: str,
            method: str,
            title: str,
            message: str,
        ) -> dict:
            out = super().merge_pull(
                repo_full_name, number, sha=sha, method=method, title=title, message=message
            )
            return {**out, "sha": _sha(f"merge:{sha}")}

    return DemoGitHub


# --- d: production error -> proven fix PR -> merge ------------------------------------


def run_prodfix_scenario(ex_dir: Path, clock: Callable[[], float]) -> ScenarioResult:
    import json

    from ido.db.models import Installation, Repository
    from ido.prodfix.events import parse_event
    from ido.prodfix.intake import record_error
    from ido.prodfix.prove import default_runner
    from ido.prodfix.sandbox import SandboxConfig, sandbox_problem
    from ido.prodfix.worker import Deps, merge_check, process_incident

    result = ScenarioResult(key="d", title=TITLES["d"])
    base = _read_tree(ex_dir / "repo")
    base_sha = _sha("kirana-shop main")
    suspect = _sha("kirana-shop PR #7 daily order reports")
    fix_commit = _sha(f"commit:tree-for-tree-{base_sha[:8]}")  # DemoGitHub's naming

    gh = demo_github_class()(
        file_contents=dict(base),
        pull={"state": "open", "merged": False, "head": {"sha": fix_commit}},
    )
    gh.branch_heads = {"main": base_sha}
    gh.blame = {"shop/reports.py:11": suspect}
    gh.pulls_by_commit = {
        suspect: [{"number": 7, "title": "Daily order reports", "merged_at": "2026-12-01"}]
    }
    # the repository's CI ("test", GitHub Actions) is green on Ido's fix commit
    gh.check_runs_by_sha = {
        fix_commit: [
            {
                "name": "test",
                "status": "completed",
                "conclusion": "success",
                "app": {"id": 15368, "slug": "github-actions"},
            }
        ]
    }

    jail = SandboxConfig(timeout_s=60, memory_mb=1024)
    problem = sandbox_problem(jail)
    if problem:
        result.notes.append(f"sandbox unavailable ({problem}): nothing is proven, no auto-merge")

    session = _fresh_session()
    scheduled: list[tuple[str, int]] = []
    try:
        inst = Installation(installation_id=1, account_login="ido-demo")
        session.add(inst)
        session.flush()
        repo = Repository(
            github_repo_id=10, installation_id=inst.id, full_name=REPO_NAME, default_branch="main"
        )
        session.add(repo)
        session.commit()

        body = json.loads((ex_dir / "prs" / "d-production-error.json").read_text("utf-8"))
        body.update({"repository": REPO_NAME, "release": base_sha})
        t0 = clock()
        # what the signed intake endpoint records (its HMAC check is covered by
        # tests/integration/test_prodfix_*.py; here the event is handed over directly)
        err = parse_event(body, repository=REPO_NAME)
        err.authenticated, err.scheme, err.key_id = True, "ido", "pfk_demoday00001"
        incident = record_error(session, err, max_per_repo_day=5).incident
        if incident is None:
            raise RuntimeError("the demo error event was not recorded as an incident")
        deps = Deps(
            github=gh,
            fix_llm=FakeLLM([PRODFIX_FIX]),
            verify_llm=FakeLLM([PRODFIX_VERDICT]),
            runner=default_runner(jail),
        )

        def schedule(incident_id: str, delay: int) -> str:
            scheduled.append((incident_id, delay))  # the merge check runs below, not on RQ
            return "demo-day-merge-check"

        with mock.patch("ido.queue.enqueue.enqueue_prodfix_merge_check", schedule):
            result.incident_status = process_incident(session, incident, repo, deps)
        result.timings["fix_pr_opened_s"] = clock() - t0
        result.fix_pr = next((c for c in gh.calls if c["op"] == "create_pull"), None)
        if scheduled:
            # CI went green: the scheduled merge check runs (after the merge the
            # fix and the test are on main, so the revert branch can undo them)
            gh._file_contents[PRODFIX_TEST_PATH] = PRODFIX_TEST  # noqa: SLF001
            fixed = apply_patch(base, PRODFIX_PATCH)["shop/reports.py"]
            merged_sha = _sha(f"merge:{fix_commit}")
            gh._file_contents[f"shop/reports.py@{merged_sha}"] = fixed  # noqa: SLF001
            result.incident_status = merge_check(session, incident, repo, gh)
            result.merge = next((c for c in gh.calls if c["op"] == "merge_pull"), None)
            comments = [c for c in gh.calls if c["op"] == "post_issue_comment"]
            result.evidence_comment = comments[-1]["body"] if comments else ""
        result.timings["total_s"] = clock() - t0
        result.proof = dict((incident.evidence or {}).get("proof") or {})
    finally:
        session.close()
    return result


# --- run + render ---------------------------------------------------------------------


def run_demo_day(
    only: tuple[str, ...] = SCENARIOS,
    *,
    ex_dir: Path | None = None,
    clock: Callable[[], float] = time.monotonic,
) -> list[ScenarioResult]:
    ex_dir = ex_dir or examples_dir()
    if not (ex_dir / "repo").is_dir():
        raise FileNotFoundError(f"demo-day examples not found at {ex_dir}")
    results: list[ScenarioResult] = []
    workdir = Path(tempfile.mkdtemp(prefix="ido-demo-day-"))
    try:
        with offline_env(workdir):
            for key in only:
                if key == "d":
                    results.append(run_prodfix_scenario(ex_dir, clock))
                else:
                    results.append(run_review_scenario(key, ex_dir, clock))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    return results


RULE = "─" * 78


def _block(label: str, body: str) -> list[str]:
    return [f"┌─ {label}", body.rstrip("\n"), "└" + "─" * 40]


def render(result: ScenarioResult) -> str:
    """One scenario, each comment exactly as GitHub receives it (raw markdown)."""
    lines = [RULE, f"PR ({result.key}) {result.title}", RULE]
    for note in result.notes:
        lines.append(f"NOTE: {note}")
    if result.key != "d":
        for c in result.inline:
            lines += _block(f"inline comment on {c.path}:{c.line}", c.body)
        lines += _block("review summary comment", result.summary)
        if result.check:
            out = result.check["output"]
            lines += _block(
                f'check run "{result.check["name"]}": {result.check["conclusion"]}',
                f"{out['title']}\n\n{out['summary']}",
            )
        if result.proof:
            p = result.proof
            lines.append(
                f"proof job: {p.get('state')} · proven {p.get('proven', 0)} · "
                f"comments edited {p.get('comments_edited', 0)}"
            )
    else:
        if result.fix_pr:
            lines += _block(
                f"fix PR opened by Ido: {result.fix_pr['title']} "
                f"({result.fix_pr['head']} -> {result.fix_pr['base']})",
                result.fix_pr["body"],
            )
        if result.merge:
            lines += _block(
                f"merged by Ido ({result.merge['method']}, pinned to {result.merge['sha'][:12]})",
                f"{result.merge['title']}\n\n{result.merge['message']}",
            )
        if result.evidence_comment:
            lines += _block("evidence comment on the fix PR", result.evidence_comment)
        lines.append(f"incident status: {result.incident_status}")
    timing = " · ".join(
        f"{k.removesuffix('_s').replace('_', ' ')} {v:.1f} s" for k, v in result.timings.items()
    )
    lines.append(f"timings: {timing}")
    return "\n".join(lines)


def render_all(results: list[ScenarioResult]) -> str:
    banner = (
        "IDO DEMO DAY, OFFLINE. Model answers are canned and GitHub is a recording fake "
        "(nothing is sent). Pipeline, gates, money guard, receipt, check run, proof sandbox, "
        "prodfix gates, storage and audit are real. Semgrep is off for a reproducible output."
    )
    return "\n\n".join([banner, *(render(r) for r in results)]) + "\n"


_VOLATILE = [
    # the sandbox's isolation layers depend on the host kernel (Landlock ABI, cgroups)
    (re.compile(r"isolation: [a-z0-9,-]+"), "isolation: <host sandbox layers>"),
    (re.compile(r"\b\d+\.\d+ s\b"), "<t> s"),
    (re.compile(r" · \d+s\*"), " · <t>s*"),
    (re.compile(r"\bin \d+(\.\d+)?\s?(ms|s)\b"), "in <t>"),
]


def normalize(text: str) -> str:
    """Stable text for the expected-output files: finding (F-) and incident
    (PF-) ids are numbered in order of appearance (also where they appear
    lower-cased, as in branch and test file names) and timings are blanked."""
    ids: dict[str, str] = {}
    for m in re.finditer(r"\b(PF|F)-[A-Z0-9]{5}\b", text):
        prefix = m.group(1)
        if m.group(0) not in ids:
            n = sum(v.startswith(prefix + "-") for v in ids.values()) + 1
            ids[m.group(0)] = f"{prefix}-ID{n:03d}"
    out = text
    for orig, new in ids.items():
        out = out.replace(orig, new)
        out = out.replace(orig.lower(), new.lower())
        out = out.replace(orig.lower().replace("-", "_"), new.lower().replace("-", "_"))
    for pattern, repl in _VOLATILE:
        out = pattern.sub(repl, out)
    return out


def add_arguments(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--only", default="", help="comma-separated scenarios (a,b,c,d); default all")
    ap.add_argument("--out", default=None, help="also write the full transcript to this file")
    ap.add_argument(
        "--write-expected",
        action="store_true",
        help="rewrite examples/demo-day/expected/<scenario>.md from this run",
    )
    ap.add_argument(
        "--check",
        action="store_true",
        help="exit 1 when a scenario's output differs from examples/demo-day/expected",
    )
    ap.add_argument(
        "--live",
        action="store_true",
        help="documentation only: prints where the live steps are and runs nothing",
    )


def run_cli(args: argparse.Namespace) -> int:
    """Exit status: 0 ok, 1 output differs from the expected files (--check),
    2 bad arguments or --live (never run from here)."""
    if args.live:
        print(LIVE_NOTE)
        return 2
    only = tuple(s.strip() for s in args.only.split(",") if s.strip()) or SCENARIOS
    bad = [s for s in only if s not in SCENARIOS]
    if bad:
        print(f"unknown scenario(s): {', '.join(bad)} (choose from a, b, c, d)")
        return 2
    results = run_demo_day(only)
    text = render_all(results)
    print(text)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    expected = examples_dir() / "expected"
    status = 0
    for r in results:
        path = expected / f"{r.key}.md"
        got = normalize(render(r))
        if args.write_expected:
            path.write_text(got + "\n", encoding="utf-8")
        elif args.check and (
            not path.is_file() or path.read_text(encoding="utf-8").rstrip("\n") != got
        ):
            print(f"DIFFERS from {path} (re-run with --write-expected after checking why)")
            status = 1
    return status


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="demo_day", description="Run the four demo-day PRs end to end, offline."
    )
    add_arguments(ap)
    return run_cli(ap.parse_args(argv))

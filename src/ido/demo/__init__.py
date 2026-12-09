"""Offline demo: a shipped diff with planted bugs + canned per-stage answers.

`ido demo` (or `make demo`) builds a throwaway git repo from BASE/HEAD below
and runs the real pipeline (single or multi) on it with `demo_llm()`, a
FakeLLM that answers each stage (triage, each specialist, verifier, judge,
single reviewer) with canned JSON anchored to that diff. No network, no key.

Everything after the LLM call is real: diff parsing, the G0 gate (including
the evidence check that rejects the planted hallucinated finding), G2 verdict
handling, the judge's ranking, storage, the audit trail and the report. The
model answers are canned and the report says so: this shows the machinery,
it is not a measurement of review quality.

`ido.demo.demo_day` (`ido demo-day`) runs the four demo-day PRs of
examples/demo-day (proof, money guard, clean PR, production fix) the same way.

`ido.demo.seed` (`ido demo-seed`) is separate: a labelled demo dataset for
the dashboard.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from ido.llm.client import FakeLLM

DEMO_FILE = "app/payments.py"

BASE = '''"""Payments helpers."""

import sqlite3


def get_conn():
    return sqlite3.connect("payments.db")
'''

HEAD = '''"""Payments helpers."""

import os
import sqlite3

PAYMENT_API_KEY = "pk_demo_4f9a2c7e1b3d8a6f"


def get_conn():
    return sqlite3.connect("payments.db")


def find_invoices(customer_id):
    conn = get_conn()
    query = f"SELECT * FROM invoices WHERE customer_id = '{customer_id}'"
    return conn.execute(query).fetchall()


def total_due(amounts):
    total = 0
    for i in range(0, len(amounts) + 1):
        total += amounts[i]
    return total


def archive_invoice(invoice_id):
    os.system("tar czf /tmp/archive.tgz invoices/" + invoice_id)
'''


def _line(snippet: str) -> int:
    """1-based line in HEAD of the first line containing `snippet`."""
    for i, text in enumerate(HEAD.splitlines(), start=1):
        if snippet in text:
            return i
    raise ValueError(f"demo snippet not in HEAD: {snippet!r}")


def _finding(
    snippet: str,
    *,
    category: str,
    severity: str,
    title: str,
    description: str,
    fix: str,
    confidence: float,
    evidence: str | None = None,
    span: int = 1,
) -> dict:
    start = _line(snippet)
    return {
        "file_path": DEMO_FILE,
        "line_start": start,
        "line_end": start + span - 1,
        "category": category,
        "severity": severity,
        "title": title,
        "description": description,
        "evidence": [evidence if evidence is not None else snippet],
        "suggested_fix": fix,
        "confidence": confidence,
    }


SQLI = _finding(
    'query = f"SELECT * FROM invoices',
    category="security",
    severity="critical",
    title="SQL injection in find_invoices",
    description=(
        "customer_id is interpolated into the SQL string, so a value like "
        "\"' OR '1'='1\" returns every customer's invoices (CWE-89)."
    ),
    fix='conn.execute("SELECT * FROM invoices WHERE customer_id = ?", (customer_id,))',
    confidence=0.95,
)
CMD = _finding(
    'os.system("tar czf /tmp/archive.tgz invoices/" + invoice_id)',
    category="security",
    severity="critical",
    title="Shell command injection in archive_invoice",
    description=(
        "invoice_id is concatenated into a shell command; '1; rm -rf ~' runs "
        "arbitrary commands (CWE-78)."
    ),
    fix='subprocess.run(["tar", "czf", "/tmp/archive.tgz", f"invoices/{invoice_id}"], check=True)',
    confidence=0.93,
)
SECRET = _finding(
    'PAYMENT_API_KEY = "pk_demo_',
    category="security",
    severity="high",
    title="Hardcoded payment API key",
    description="A payment credential is committed in source; anyone with repo access has it.",
    fix='PAYMENT_API_KEY = os.environ["PAYMENT_API_KEY"]',
    confidence=0.9,
)
OFF_BY_ONE = _finding(
    "for i in range(0, len(amounts) + 1):",
    category="correctness",
    severity="high",
    title="Off-by-one: total_due reads past the end of amounts",
    description="range(0, len(amounts) + 1) indexes amounts[len(amounts)] and raises IndexError.",
    fix="for amount in amounts: total += amount",
    confidence=0.92,
    span=2,
)
CONN_LEAK = _finding(
    "conn = get_conn()",
    category="performance",
    severity="medium",
    title="Database connection is never closed",
    description="find_invoices opens a connection per call and never closes it.",
    fix="with closing(get_conn()) as conn: ...",
    confidence=0.7,
)
# Planted hallucination: the quote does not exist in the diff -> G0 rejects it.
HALLUCINATED = _finding(
    "def total_due(amounts):",
    category="correctness",
    severity="high",
    title="Division by zero on empty amounts",
    description="total_due divides by len(amounts) without checking for an empty list.",
    fix="Return 0 for an empty list.",
    confidence=0.88,
    evidence="return total / len(amounts)",
)
# Under the confidence floor -> G0 rejects it.
WEAK_TESTS = _finding(
    "def total_due(amounts):",
    category="tests",
    severity="low",
    title="No tests for total_due",
    description="The new helper has no unit test.",
    fix="Add a test for an empty and a one-element list.",
    confidence=0.4,
)

SPECIALIST_ANSWERS: dict[str, list[dict]] = {
    "security": [SQLI, CMD, SECRET],
    "correctness": [OFF_BY_ONE, HALLUCINATED],
    "performance": [CONN_LEAK],
    "tests": [WEAK_TESTS],
}
PLAUSIBLE_TITLES = {CONN_LEAK["title"]}


def _verifier_answer(user: str) -> dict:
    verdicts = []
    for index, title in re.findall(r"^### (\d+)\. .*\ntitle: (.*)$", user, flags=re.MULTILINE):
        plausible = title.strip() in PLAUSIBLE_TITLES
        verdicts.append(
            {
                "index": int(index),
                "verdict": "PLAUSIBLE" if plausible else "CONFIRMED",
                "justification": (
                    "Leak is real but low impact for short-lived scripts."
                    if plausible
                    else "Re-derived from the quoted lines; the defect is real."
                ),
            }
        )
    return {"verdicts": verdicts}


def _judge_answer(user: str) -> dict:
    keys = re.findall(r"^- (F-[A-Z0-9]+) ", user, flags=re.MULTILINE)
    return {
        "summary": (
            "Two critical injection bugs (SQL and shell), a committed credential and an "
            "off-by-one that crashes total_due. (Canned offline-demo answer.)"
        ),
        "decisions": [{"external_key": k, "post": True} for k in keys],
    }


def _answer(call: dict) -> dict:
    system, user = call["system"], call["user"]
    if "TriageAgent" in system or "triage stage" in system:
        return {
            "pr_type": "code",
            "risk_areas": ["sql", "shell", "secrets", "loop bounds"],
            "run_specialists": ["security", "correctness", "performance", "tests"],
            "injection_flag": False,
        }
    m = re.search(r"Ido's (\w+) specialist", system)
    if m:
        role = m.group(1)
        found = SPECIALIST_ANSWERS.get(role, [])
        return {"findings": found, "injection_flag": False, "summary": f"{role}: {len(found)}"}
    if "VerifierAgent" in system or "attack findings" in system:
        return _verifier_answer(user)
    if "JudgeAgent" in system or "Ido's judge" in system:
        return _judge_answer(user)
    # single-pipeline ReviewerAgent: everything in one answer
    findings = [f for group in SPECIALIST_ANSWERS.values() for f in group]
    return {
        "findings": findings,
        "injection_flag": False,
        "summary": "Canned offline-demo review of the shipped payments diff.",
    }


def demo_llm() -> FakeLLM:
    """Canned answers for every stage, anchored to the shipped demo diff."""
    llm = FakeLLM(selector=_answer)
    llm.model = "canned-demo (offline, no API calls)"
    return llm


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        [
            "git",
            "-C",
            str(repo),
            "-c",
            "user.email=demo@ido.local",
            "-c",
            "user.name=ido-demo",
            *args,
        ],
        check=True,
        capture_output=True,
    )


def make_demo_repo(path: Path) -> Path:
    """Create a git repo with branches main (BASE) and feature (HEAD)."""
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    target = path / DEMO_FILE
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(BASE, encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", "payments: connection helper")
    _git(path, "checkout", "-q", "-b", "feature")
    target.write_text(HEAD, encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", "payments: invoices, totals, archiving")
    return path

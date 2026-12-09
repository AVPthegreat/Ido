"""Seeded demo dataset for the dashboard (`ido demo-seed`).

Labelled as demo everywhere it surfaces: the installation account is
`ido-demo`, every repository is `ido-demo/*` with `config.demo = true`
(the API returns `demo: true`, the dashboard shows a "Demo data" badge), and
re-analysis is refused for demo repositories. Nothing here claims to be a
real review: the findings are hand-written examples of what the pipeline
stores, so the dashboard can be shown before a live GitHub App is installed.

No benchmark numbers are seeded: the benchmark page shows only real eval
runs written by the harness (`ido eval run`).

Idempotent: if the demo installation exists, nothing is written.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.db.models import (
    Finding,
    GateCheck,
    Installation,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
)
from ido.resolution.service import apply_resolution

DEMO_INSTALLATION_ID = 990_001
ACTOR = "ido-worker"


def _ago(minutes: float) -> datetime:
    return (datetime.now(UTC) - timedelta(minutes=minutes)).replace(tzinfo=None)


def _multi_models(model: str = "demo-model") -> dict:
    usage = {"model": model, "prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}
    return {
        "pipeline": "multi",
        "triage": {"prompt_version": "triage-v1", "pr_type": "code", "usage": usage},
        "specialists": {
            role: {"prompt_version": "specialist-v1", "drafts": 1, "usage": usage}
            for role in ("security", "correctness", "performance", "tests")
        },
        "verifier": {"prompt_version": "verifier-v1", "usage": usage},
        "judge": {"prompt_version": "judge-v1", "usage": usage},
        "demo": True,
    }


FINDINGS_PR1 = [
    {
        "key": "F-DEMQ1",
        "category": "security",
        "severity": "critical",
        "file": "app/payments/refunds.py",
        "lines": (42, 43),
        "title": "SQL query built by string concatenation (SQL injection)",
        "description": (
            "The refund lookup builds SQL by concatenating `order_id`, which comes from the "
            "request body. A value such as `1 OR 1=1` changes the query and returns every "
            "refund. Parameterised queries keep the value as data, never as SQL."
        ),
        "quotes": ['cursor.execute("SELECT * FROM refunds WHERE order_id = " + order_id)'],
        "fix": 'cursor.execute("SELECT * FROM refunds WHERE order_id = %s", (order_id,))',
        "confidence": 0.94,
        "verdict": "CONFIRMED",
        "justification": "order_id flows from request.json without validation into execute().",
        "signals": ["sql_string_concat"],
    },
    {
        "key": "F-DEMQ2",
        "category": "security",
        "severity": "high",
        "file": "app/payments/client.py",
        "lines": (8, 8),
        "title": "Hardcoded payment provider API key",
        "description": (
            "A live-looking secret key is committed in source. Anyone with read access to the "
            "repository (or its history) can use it. Load it from the environment or a secret "
            "manager, and rotate the exposed key."
        ),
        "quotes": ['PAYMENT_API_KEY = "sk_live_EXAMPLEONLY000000000"'],
        "fix": 'PAYMENT_API_KEY = os.environ["PAYMENT_API_KEY"]',
        "confidence": 0.9,
        "verdict": "CONFIRMED",
        "justification": "Literal key assigned at module level; no env lookup.",
        "signals": ["hardcoded_secret"],
    },
    {
        "key": "F-DEMQ3",
        "category": "correctness",
        "severity": "medium",
        "file": "app/payments/refunds.py",
        "lines": (57, 58),
        "title": "Off-by-one: loop skips the last refund line",
        "description": (
            "`range(len(lines) - 1)` stops one item early, so the last refund line is never "
            "added to the total. For a single-line refund the total is always 0."
        ),
        "quotes": ["for i in range(len(lines) - 1):"],
        "fix": "for line in lines:\n    total += line.amount",
        "confidence": 0.81,
        "verdict": "CONFIRMED",
        "justification": "The loop bound excludes index len(lines) - 1.",
        "signals": [],
    },
    {
        "key": "F-DEMQ4",
        "category": "performance",
        "severity": "low",
        "file": "app/payments/report.py",
        "lines": (19, 21),
        "title": "Database query inside a loop (N+1)",
        "description": (
            "Each order triggers its own customer query. With 1,000 orders this is 1,001 "
            "round trips; one query with an IN clause or a join does the same work."
        ),
        "quotes": ["customer = Customer.objects.get(id=order.customer_id)"],
        "fix": "customers = Customer.objects.in_bulk([o.customer_id for o in orders])",
        "confidence": 0.7,
        "verdict": "PLAUSIBLE",
        "justification": "Likely N+1; the loop size depends on the report range.",
        "signals": [],
    },
]

REJECTED_PR1 = {
    "key": "F-DEMR1",
    "category": "correctness",
    "severity": "medium",
    "file": "app/payments/refunds.py",
    "lines": (120, 121),
    "title": "Possible None dereference of refund.customer",
    "description": "refund.customer may be None when the refund is anonymous.",
    "quotes": ["refund.customer.email"],
    "fix": "",
    "confidence": 0.62,
    "reason": "anchor_in_hunk: line 120 is outside every changed hunk",
}

FINDINGS_PR2 = [
    {
        "key": "F-DEMW1",
        "category": "security",
        "severity": "high",
        "file": "src/components/Comment.tsx",
        "lines": (14, 14),
        "title": "User HTML rendered with dangerouslySetInnerHTML (XSS)",
        "description": (
            "Comment bodies come from other users and are inserted as raw HTML. A comment "
            "containing a script-bearing element runs in every reader's browser. Render text, "
            "or sanitise with a vetted library first."
        ),
        "quotes": ["<div dangerouslySetInnerHTML={{ __html: comment.body }} />"],
        "fix": "<div>{comment.body}</div>",
        "confidence": 0.88,
        "verdict": "CONFIRMED",
        "justification": "comment.body is user-controlled API data.",
        "signals": [],
    },
    {
        "key": "F-DEMW2",
        "category": "tests",
        "severity": "low",
        "file": "src/components/Comment.test.tsx",
        "lines": (3, 9),
        "title": "New rendering path has no test for empty comments",
        "description": "The empty-body branch added in this PR is not covered by any test.",
        "quotes": ["if (!comment.body) return null;"],
        "fix": "Add a test that renders <Comment comment={{ body: '' }} /> and expects nothing.",
        "confidence": 0.66,
        "verdict": "PLAUSIBLE",
        "justification": "No test file references the empty case.",
        "signals": [],
    },
]


def _finding(review: Review, head: str, spec: dict, *, rejected: bool = False) -> Finding:
    verifier = (
        None
        if rejected
        else {
            "verdict": spec["verdict"],
            "justification": spec["justification"],
            "corroboration": spec.get("signals") or None,
        }
    )
    return Finding(
        review_id=review.id,
        external_key=spec["key"],
        category=spec["category"],
        severity=spec["severity"],
        file_path=spec["file"],
        line_start=spec["lines"][0],
        line_end=spec["lines"][1],
        anchor_sha=head,
        hunk_header=f"@@ -{spec['lines'][0] - 3},6 +{spec['lines'][0] - 3},8 @@",
        title=spec["title"],
        description=spec["description"],
        evidence={"quotes": spec["quotes"], "verifier": verifier},
        suggested_fix=spec["fix"],
        confidence=spec["confidence"],
        gate_status="rejected" if rejected else "passed",
        gate_reason={"rejection": spec["reason"]} if rejected else {},
        comment_id=None if rejected else 4_000_000 + sum(map(ord, spec["key"])),
    )


def _checks(session: Session, finding: Finding, rejected: bool) -> None:
    names = ["file_in_diff", "anchor_in_hunk", "confidence_threshold", "duplicate_claim"]
    for name in names:
        result = "fail" if rejected and name == "anchor_in_hunk" else "pass"
        session.add(GateCheck(finding_id=finding.id, check_name=name, result=result, detail={}))


def _job(
    session: Session,
    pr: PullRequest,
    status: str,
    *,
    enqueued: float,
    took: float | None,
    error: str | None = None,
) -> ReviewJob:
    job = ReviewJob(
        id=uuid.uuid4(),
        pull_request_id=pr.id,
        trigger="webhook",
        commit_sha=pr.head_sha,
        status=status,
        attempt=1 if status != "queued" else 0,
        enqueued_at=_ago(enqueued),
        started_at=_ago(enqueued - 0.05) if status != "queued" else None,
        finished_at=_ago(enqueued - 0.05 - took) if took is not None else None,
        error=error,
        worker_id="demo-worker" if status != "queued" else None,
    )
    session.add(job)
    session.flush()
    for action in ("job_created", "webhook_received", "job_enqueued"):
        audit(
            session,
            actor="ido-api",
            action=action,
            entity_type="review_job",
            entity_id=job.id,
            job_id=job.id,
            payload={"demo": True, "pull_request_id": pr.id},
        )
    return job


def _reviewed_pr(
    session: Session,
    repo: Repository,
    *,
    number: int,
    title: str,
    author: str,
    findings: list[dict],
    rejected: list[dict],
    minutes_ago: float,
) -> tuple[PullRequest, list[Finding]]:
    head = uuid.uuid4().hex + uuid.uuid4().hex[:8]
    pr = PullRequest(
        repository_id=repo.id,
        number=number,
        head_sha=head,
        base_sha=uuid.uuid4().hex,
        head_ref=f"feature/demo-{number}",
        base_ref="main",
        state="open",
        author_login=author,
        title=title,
        opened_at=_ago(minutes_ago + 5),
        updated_at=_ago(minutes_ago),
    )
    session.add(pr)
    session.flush()
    job = _job(session, pr, "succeeded", enqueued=minutes_ago, took=0.7)
    review = Review(
        review_job_id=job.id,
        pull_request_id=pr.id,
        commit_sha=head,
        summary=f"{len(findings)} findings posted after the verification gate.",
        models=_multi_models(),
        status="posted",
        comment_id=3_000_000 + number,
    )
    session.add(review)
    session.flush()
    rows = []
    for spec in findings:
        f = _finding(review, head, spec)
        session.add(f)
        session.flush()
        _checks(session, f, rejected=False)
        rows.append(f)
    for spec in rejected:
        f = _finding(review, head, spec, rejected=True)
        session.add(f)
        session.flush()
        _checks(session, f, rejected=True)
    for action in ("gate_completed", "verifier_completed", "judge_completed", "review_posted"):
        audit(
            session,
            actor=ACTOR,
            action=action,
            entity_type="review_job",
            entity_id=job.id,
            job_id=job.id,
            payload={"demo": True},
        )
    return pr, rows


def seed_demo(session: Session) -> str:
    if session.scalar(
        select(Installation.id).where(Installation.installation_id == DEMO_INSTALLATION_ID)
    ):
        return "demo dataset already present; nothing written"

    inst = Installation(
        installation_id=DEMO_INSTALLATION_ID,
        account_login="ido-demo",
        account_type="Organization",
        status="active",
        last_event_at=_ago(3),
        last_event="pull_request.synchronize",
    )
    session.add(inst)
    session.flush()
    payments = Repository(
        github_repo_id=990_000_001,
        installation_id=inst.id,
        full_name="ido-demo/payments-api",
        config={"demo": True},
    )
    web = Repository(
        github_repo_id=990_000_002,
        installation_id=inst.id,
        full_name="ido-demo/web-frontend",
        config={"demo": True},
    )
    session.add_all([payments, web])
    session.flush()
    audit(
        session,
        actor="ido-api",
        action="installation_created",
        entity_type="installation",
        entity_id=inst.id,
        payload={"demo": True, "repositories_added": [payments.full_name, web.full_name]},
    )

    _, pr1_findings = _reviewed_pr(
        session,
        payments,
        number=42,
        title="Add partial refunds endpoint",
        author="demo-dev-asha",
        findings=FINDINGS_PR1,
        rejected=[REJECTED_PR1],
        minutes_ago=35,
    )
    _, pr2_findings = _reviewed_pr(
        session,
        web,
        number=7,
        title="Render rich comments",
        author="demo-dev-ravi",
        findings=FINDINGS_PR2,
        rejected=[],
        minutes_ago=90,
    )

    # Human decisions, through the same service the API and /ido commands use.
    by_key = {f.external_key: f for f in pr1_findings + pr2_findings}
    apply_resolution(
        session,
        finding=by_key["F-DEMQ3"],
        action="RESOLVED",
        reason="Fixed in 3f2c1a0: loop now iterates over every line.",
        actor="user:demo-reviewer-meera",
        via="pr_comment",
    )
    apply_resolution(
        session,
        finding=by_key["F-DEMQ4"],
        action="DISMISSED",
        reason="Report runs nightly on at most 50 orders; not worth the change now.",
        actor="user:demo-reviewer-meera",
        via="api",
    )
    apply_resolution(
        session,
        finding=by_key["F-DEMW2"],
        action="FALSE_POSITIVE",
        reason="Covered by Comment.empty.test.tsx, added in the same PR.",
        actor="user:demo-reviewer-ravi",
        via="api",
    )

    # One PR mid-review and one whose review failed, to show job states.
    pr3 = PullRequest(
        repository_id=payments.id,
        number=43,
        head_sha=uuid.uuid4().hex + uuid.uuid4().hex[:8],
        head_ref="feature/currency-rounding",
        base_ref="main",
        author_login="demo-dev-asha",
        title="Round currency amounts with Decimal",
        opened_at=_ago(4),
        updated_at=_ago(2),
    )
    pr4 = PullRequest(
        repository_id=web.id,
        number=8,
        head_sha=uuid.uuid4().hex + uuid.uuid4().hex[:8],
        head_ref="chore/bump-deps",
        base_ref="main",
        author_login="demo-dev-ravi",
        title="Bump frontend dependencies",
        opened_at=_ago(60),
        updated_at=_ago(55),
    )
    session.add_all([pr3, pr4])
    session.flush()
    _job(session, pr3, "running", enqueued=2, took=None)
    _job(
        session,
        pr4,
        "dead",
        enqueued=55,
        took=0.2,
        error="LLMError: LLM provider unavailable after 3 attempts",
    )
    session.flush()
    return (
        "demo dataset written: installation ido-demo, 2 repositories, 4 pull requests, "
        f"{len(pr1_findings) + len(pr2_findings) + 1} findings, 3 human resolutions"
    )

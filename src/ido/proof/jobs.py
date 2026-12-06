"""The deferred proof job: proofs run AFTER the review comment is posted.

A review never waits on a proof. The pipeline posts its comment, then
`schedule_proofs` records which serious findings to prove and queues one job
per review (only the review id travels on the queue). The job
(`run_proof_job`) runs the proof stage within a time budget
(IDO_PROOF_JOB_BUDGET_SECONDS) and, as each proof finishes, edits that
finding's posted comment: PROVEN adds the badge and the proof block, not
proven adds one line. Anything else (an error, a skip, the budget running
out, the job dying) leaves the comment exactly as posted: a proof never
removes or delays a finding.

The job runs on its own RQ queue (IDO_PROOF_QUEUE, default "proof"), served
by a separate worker (IDO_WORKER_QUEUES=proof): a review worker (default
queues "review,fix") never picks up a proof job, so a proof that holds a
worker for minutes never delays another tenant's review.

One run per review: the queued -> running step is a compare-and-set UPDATE
(`WHERE state = 'queued'`, row count checked), so a second run of the same
review does nothing. A "running" row older than the budget plus a grace
(the worker was killed) counts as failed. With IDO_PAUSED the job is
cancelled before it spends or edits anything.

Before each comment edit the PR head is read: when the PR has new commits
since the reviewed sha, the comment says "PROVEN on commit <short sha>" and
that the proof was not re-run on the newer commits (never PROVEN as if
current). When the job ends, the summary's "proofs are running" line becomes
the final count ("Proof tests finished: 2 of 3 proven.").

State lives in review.models["proof"]:
  {"enabled": True, "state": "queued" | "running" | "done" | "cancelled" |
   "failed" | "enqueue_failed", "keys": [...], "head_sha", "base_sha",
   "started_at" (wall clock, while running), ...stage meta}
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable

import httpx
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import Settings, get_settings
from ido.db.models import Finding, PullRequest, Repository, Review
from ido.github.client import GitHubError
from ido.llm.client import LLMClient
from ido.llm.schema import FindingCategory, FindingDraft, FindingSeverity
from ido.proof.stage import (
    ACTOR,
    SERIOUS,
    HeadIndexCache,
    proof_gate,
    run_proof_stage,
    severity_of,
)
from ido.repo_config import RepoConfig
from ido.review.poster import (
    UNKNOWN_HEAD,
    proofs_failed_line,
    proofs_final_line,
    with_proof_result,
    with_proofs_final,
)
from ido.verify.gate import GatedFinding

logger = logging.getLogger("ido.proof.jobs")

Enqueuer = Callable[[str], object]
_enqueuer: Enqueuer | None = None


def set_enqueuer(fn: Enqueuer | None) -> None:
    """Replace how a proof job is queued (tests, the timing script); None =
    the real RQ queue."""
    global _enqueuer
    _enqueuer = fn


def proof_rq_job_id(review_id: int) -> str:
    return f"proof-{review_id}"


def _enqueue_rq(review_id: str) -> str:
    import redis as redis_lib
    from rq import Queue

    settings = get_settings()
    queue = Queue(
        proof_queue_name(settings), connection=redis_lib.Redis.from_url(settings.redis_url)
    )
    rq_job = queue.enqueue(
        "ido.proof.jobs.run_proof_job",
        review_id,
        # no retry: a proof that did not finish leaves its finding as posted
        job_timeout=int(job_budget(settings)) + 120,
        job_id=proof_rq_job_id(int(review_id)),
    )
    return str(rq_job.id)


DEFAULT_PROOF_QUEUE = "proof"
# a "running" row older than the budget plus this (the RQ job timeout is the
# budget + 120 s) belongs to a worker that died: it counts as failed
STALE_GRACE_S = 180.0


def proof_queue_name(settings: Settings) -> str:
    """The RQ queue of proof jobs: never a review queue by default."""
    return settings.proof_queue.strip() or DEFAULT_PROOF_QUEUE


def job_budget(settings: Settings) -> float:
    return max(30.0, float(settings.proof_job_budget_seconds))


def stale_after(settings: Settings) -> float:
    """Seconds after which a "running" proof job is considered dead."""
    return job_budget(settings) + STALE_GRACE_S


def is_stale(meta: dict, settings: Settings, now: float) -> bool:
    """True for a "running" proof job whose worker must have died."""
    if meta.get("state") != "running":
        return False
    try:
        started = float(meta.get("started_at") or 0.0)
    except (TypeError, ValueError):
        started = 0.0
    return now - started > stale_after(settings)


def proof_candidates(findings: list[GatedFinding]) -> list[str]:
    return [g.external_key for g in findings if severity_of(g) in SERIOUS]


def pending_count(settings: Settings, cfg: RepoConfig, findings: list[GatedFinding]) -> int:
    """How many proofs the review will queue once posted (0 when proof is off)."""
    if proof_gate(settings, cfg):
        return 0
    return len(proof_candidates(findings))


def schedule_proofs(
    session: Session,
    *,
    review: Review,
    job_id: object,
    findings: list[GatedFinding],
    cfg: RepoConfig,
    settings: Settings,
    head_sha: str,
    base_sha: str,
) -> dict:
    """Queue the proof job for a review that has just been posted.

    Never raises for a queue problem: the review is already posted."""
    reason = proof_gate(settings, cfg)
    if reason:
        return {"enabled": False, "reason": reason}
    keys = proof_candidates(findings)
    meta: dict = {
        "enabled": True,
        "state": "queued" if keys else "done",
        "candidates": len(keys),
        "keys": keys,
        "head_sha": head_sha,
        "base_sha": base_sha,
        "budget_s": job_budget(settings),
    }
    review.models = {**review.models, "proof": dict(meta)}
    session.commit()
    if not keys:
        return meta
    try:
        handle = (_enqueuer or _enqueue_rq)(str(review.id))
    except Exception as exc:  # noqa: BLE001 - redis down etc.: the review stands
        meta = {**meta, "state": "enqueue_failed", "error": str(exc)[:300]}
        review.models = {**review.models, "proof": dict(meta)}
        audit(
            session,
            actor=ACTOR,
            action="proof_job_enqueue_failed",
            entity_type="review",
            entity_id=review.id,
            job_id=job_id,  # type: ignore[arg-type]
            payload={"error": str(exc)[:300], "candidates": len(keys)},
        )
        session.commit()
        return meta
    audit(
        session,
        actor=ACTOR,
        action="proof_job_queued",
        entity_type="review",
        entity_id=review.id,
        job_id=job_id,  # type: ignore[arg-type]
        payload={"candidates": len(keys), "queue_handle": str(handle)[:100]},
    )
    session.commit()
    return meta


def _gated(row: Finding) -> GatedFinding | None:
    try:
        draft = FindingDraft(
            file_path=row.file_path,
            line_start=row.line_start,
            line_end=max(row.line_end, row.line_start),
            category=FindingCategory(row.category),
            severity=FindingSeverity(row.severity),
            title=row.title,
            description=row.description or "-",
            evidence=list((row.evidence or {}).get("quotes") or [])[:10],
            suggested_fix=row.suggested_fix or "",
            confidence=row.confidence,
        )
    except ValueError:
        return None
    return GatedFinding(draft=draft, external_key=row.external_key, gate_status="passed")


class CommentEditor:
    """Edits the posted inline comment of a finding with its proof result.

    Comments are found by the finding key in the posted footer. Edit first;
    if the edit fails, add a reply under the comment. A GitHub problem is
    audited and swallowed: the finding stays as posted."""

    def __init__(
        self,
        session: Session,
        *,
        github: object,
        review: Review,
        repo: str,
        number: int,
        reviewed_sha: str = "",
    ) -> None:
        self.session = session
        self.github = github
        self.review = review
        self.repo = repo
        self.number = number
        self.reviewed_sha = reviewed_sha
        self._comments: dict[str, dict] | None = None
        self.edited = 0
        self.stale_head = ""  # the newer PR head seen before an edit (UNKNOWN_HEAD: unread)

    def _head_now(self) -> str:
        """'' when the PR head is still the reviewed sha, else the newer head
        (UNKNOWN_HEAD when it cannot be read: labelled, never shown as current)."""
        if not self.reviewed_sha:
            return ""
        try:
            pull = self.github.get_pull(self.repo, self.number)  # type: ignore[attr-defined]
            now = str(((pull or {}).get("head") or {}).get("sha") or "")
        except (GitHubError, httpx.HTTPError):
            now = ""
        if not now:
            return UNKNOWN_HEAD
        return "" if now == self.reviewed_sha else now

    def _by_key(self) -> dict[str, dict]:
        if self._comments is None:
            self._comments = {}
            if self.review.comment_id:
                listed = self.github.list_review_comments(  # type: ignore[attr-defined]
                    self.repo, self.number, int(self.review.comment_id)
                )
                for c in listed:
                    body = str(c.get("body", ""))
                    for line in reversed(body.splitlines()):
                        # the footer format_inline_comment writes: *KEY · confidence 0.90 · ...*
                        if line.startswith("*") and " · confidence " in line:
                            self._comments.setdefault(line[1:].split(" · ", 1)[0], c)
                            break
        return self._comments

    def apply(self, g: GatedFinding, proof: dict) -> None:
        if proof.get("status") not in ("proven", "not_proven"):
            return  # error / skipped / timeout: the comment stays as posted
        action, payload = "proof_comment_updated", {"status": proof.get("status")}
        try:
            comment = self._by_key().get(g.external_key)
            if comment is None:
                action = "proof_comment_missing"
            else:
                # the PR may have moved on while the proof ran: check right before the edit
                newer = self._head_now()
                if newer:
                    self.stale_head = newer
                    payload["stale_head"] = newer
                    proof = {**proof, "head_sha": self.reviewed_sha, "stale_head": newer}
                body = with_proof_result(str(comment.get("body", "")), proof)
                if body:
                    payload["comment_id"] = comment.get("id")
                    try:
                        self.github.update_review_comment(  # type: ignore[attr-defined]
                            self.repo, int(comment["id"]), body
                        )
                        comment["body"] = body
                        self.edited += 1
                    except (GitHubError, httpx.HTTPError) as exc:
                        reply = body.split("<!-- ido-proof -->", 1)[-1].strip()
                        self.github.reply_to_review_comment(  # type: ignore[attr-defined]
                            self.repo, self.number, int(comment["id"]), reply
                        )
                        action = "proof_comment_replied"
                        payload["edit_error"] = str(exc)[:200]
        except (GitHubError, httpx.HTTPError) as exc:
            action = "proof_comment_failed"
            payload["error"] = str(exc)[:300]
        audit(
            self.session,
            actor=ACTOR,
            action=action,
            entity_type="finding",
            entity_id=g.external_key,
            job_id=self.review.review_job_id,
            payload=payload,
        )
        self.session.commit()


def _set_meta(session: Session, review: Review, meta: dict) -> None:
    review.models = {**(review.models or {}), "proof": dict(meta)}
    session.commit()


def _transition(session: Session, review: Review, *, expect: str, meta: dict) -> bool:
    """Compare-and-set the proof state: write `meta` only if the stored state
    is still `expect` (one UPDATE, row count checked). False = another run got
    there first; nothing is written."""
    models = {**(review.models or {}), "proof": dict(meta)}
    result = session.execute(
        update(Review)
        .where(Review.id == review.id, Review.models[("proof", "state")].as_string() == expect)
        .values(models=models)
        .execution_options(synchronize_session=False)
    )
    session.commit()
    session.refresh(review)
    return int(getattr(result, "rowcount", 0) or 0) == 1


def _location(session: Session, review: Review) -> tuple[str, int]:
    pr = session.get(PullRequest, review.pull_request_id)
    repo = session.get(Repository, pr.repository_id) if pr is not None else None
    return (repo.full_name if repo else "", pr.number if pr else 0)


def _update_summary(
    session: Session, *, github: object, review: Review, repo: str, number: int, line: str
) -> bool:
    """Replace the summary's "proofs are running" line with `line` (best effort:
    a GitHub problem is audited and the summary stays as posted)."""
    body = with_proofs_final(review.summary or "", line)
    if not body or not review.comment_id or not repo:
        return False
    action, payload = "proof_summary_updated", {"line": line[:200]}
    ok = True
    try:
        github.update_review(repo, number, int(review.comment_id), body)  # type: ignore[attr-defined]
        review.summary = body
    except (GitHubError, httpx.HTTPError) as exc:
        action, ok = "proof_summary_update_failed", False
        payload["error"] = str(exc)[:300]
    audit(
        session,
        actor=ACTOR,
        action=action,
        entity_type="review",
        entity_id=review.id,
        job_id=review.review_job_id,
        payload=payload,
    )
    session.commit()
    return ok


def cancel_if_paused(session: Session, review: Review, settings: Settings) -> dict | None:
    """IDO_PAUSED: cancel a queued proof job before it spends or edits
    anything (like the review job). None when not paused."""
    if not settings.paused:
        return None
    meta = dict((review.models or {}).get("proof") or {})
    if meta.get("state") != "queued":
        return meta
    meta.update(state="cancelled", reason="the server is paused (IDO_PAUSED)")
    if _transition(session, review, expect="queued", meta=meta):
        audit(
            session,
            actor=ACTOR,
            action="proof_job_skipped_paused",
            entity_type="review",
            entity_id=review.id,
            job_id=review.review_job_id,
            payload={},
        )
        session.commit()
    return dict((review.models or {}).get("proof") or {})


def run_proof_job_with(
    session: Session,
    *,
    review_id: int | str,
    github: object,
    client: LLMClient,
    settings: Settings | None = None,
    clock: Callable[[], float] = time.monotonic,
    wall: Callable[[], float] = time.time,
    indexes: HeadIndexCache | None = None,
) -> dict:
    """Run the queued proofs of one review and update its posted comments."""
    s = settings or get_settings()
    review = session.get(Review, int(review_id))
    if review is None:
        return {"state": "missing"}
    meta = dict((review.models or {}).get("proof") or {})
    if is_stale(meta, s, wall()):
        # the worker running it died (killed, OOM, host restart): failed, not stuck
        failed = {**meta, "state": "failed", "error": "the proof worker stopped (stale run)"}
        if _transition(session, review, expect="running", meta=failed):
            audit(
                session,
                actor=ACTOR,
                action="proof_job_failed",
                entity_type="review",
                entity_id=review.id,
                job_id=review.review_job_id,
                payload={"error": failed["error"], "started_at": meta.get("started_at")},
            )
            session.commit()
            repo, number = _location(session, review)
            _update_summary(
                session,
                github=github,
                review=review,
                repo=repo,
                number=number,
                line=proofs_failed_line(),
            )
        return dict((review.models or {}).get("proof") or {})
    if meta.get("state") != "queued":
        return meta  # done already, running elsewhere, or never queued: idempotent
    paused = cancel_if_paused(session, review, s)
    if paused is not None:
        return paused
    if not s.proof_enabled:
        meta.update(state="cancelled", reason="proof was switched off on this server")
        _transition(session, review, expect="queued", meta=meta)
        return dict((review.models or {}).get("proof") or {})
    # claim the review: exactly one run moves it from queued to running
    claimed = {**meta, "state": "running", "started_at": wall()}
    if not _transition(session, review, expect="queued", meta=claimed):
        return dict((review.models or {}).get("proof") or {})
    meta = claimed

    keys = list(meta.get("keys") or [])
    rows = {
        r.external_key: r
        for r in session.scalars(
            select(Finding).where(Finding.review_id == review.id, Finding.external_key.in_(keys))
        )
        if r.proof_status is None
    }
    findings = [g for k in keys if k in rows and (g := _gated(rows[k])) is not None]
    repo, number = _location(session, review)
    head_sha = str(meta.get("head_sha") or review.commit_sha)
    editor = CommentEditor(
        session,
        github=github,
        review=review,
        repo=repo,
        number=number,
        reviewed_sha=head_sha,
    )
    deadline = clock() + job_budget(s)
    stage = run_proof_stage(
        session,
        job_id=review.review_job_id,
        repo_full_name=editor.repo,
        github=github,
        head_sha=head_sha,
        base_sha=str(meta.get("base_sha") or ""),
        findings=findings,
        rows=rows,
        client=client,
        # the repository opted in when the review was queued (.ido.yml proof: true)
        cfg=RepoConfig(proof=True),
        settings=s,
        time_left=lambda: deadline - clock(),
        on_result=editor.apply,
        indexes=indexes,
    )
    total = len(keys)
    meta.update({k: v for k, v in stage.items() if k != "enabled"})
    meta.update(state="done", comments_edited=editor.edited, candidates=total)
    meta.pop("started_at", None)
    if editor.stale_head:
        meta["stale_head"] = editor.stale_head
    _set_meta(session, review, meta)
    proven = int(stage.get("proven") or 0)
    meta["summary_updated"] = _update_summary(
        session,
        github=github,
        review=review,
        repo=repo,
        number=number,
        line=proofs_final_line(
            proven=proven,
            total=total,
            not_run=int(stage.get("budget_stopped") or 0),
            stale_sha=editor.stale_head if proven else "",
            head_sha=head_sha,
        ),
    )
    _set_meta(session, review, meta)
    return meta


def _mark_failed(session: Session, review_id: int, exc: Exception) -> None:
    review = session.get(Review, review_id)
    if review is None:
        return
    meta = dict((review.models or {}).get("proof") or {})
    meta.update(state="failed", error=f"{type(exc).__name__}: {exc}"[:300])
    review.models = {**review.models, "proof": dict(meta)}
    audit(
        session,
        actor=ACTOR,
        action="proof_job_failed",
        entity_type="review",
        entity_id=review.id,
        job_id=review.review_job_id,
        payload={"error": meta["error"]},
    )
    session.commit()


def run_proof_job(review_id: str) -> None:
    """RQ entrypoint: one review's proofs, after its comment was posted."""
    from ido.db.session import get_session_factory
    from ido.llm.budget import BudgetGuard, budget_router
    from ido.llm.router import build_router
    from ido.review.jobs import build_github_client

    session = get_session_factory()()
    try:
        review = session.get(Review, int(review_id))
        if review is None:
            logger.warning("proof job: review %s not found", review_id)
            return
        if cancel_if_paused(session, review, get_settings()) is not None:
            return  # paused: no GitHub client, no model router, nothing spent
        pr = session.get(PullRequest, review.pull_request_id)
        repo = session.get(Repository, pr.repository_id) if pr is not None else None
        if repo is None:
            return
        # the proof spend continues the review job's budget (BR-009 caps)
        guard = BudgetGuard.for_job(
            session, review_job_id=review.review_job_id, installation_id=repo.installation_id
        )
        router = budget_router(build_router(), guard)
        github: object | None = None
        try:
            github = build_github_client(session, repo)
            run_proof_job_with(
                session,
                review_id=review.id,
                github=github,
                client=router.for_role("proof"),
            )
        except Exception as exc:  # noqa: BLE001 - a proof failure never touches the review
            logger.exception("proof job for review %s failed", review_id)
            session.rollback()
            _mark_failed(session, review.id, exc)
            if github is not None:
                with contextlib.suppress(Exception):  # best effort: the findings stand
                    _update_summary(
                        session,
                        github=github,
                        review=review,
                        repo=repo.full_name,
                        number=pr.number if pr is not None else 0,
                        line=proofs_failed_line(),
                    )
        finally:
            guard.flush(session)
            session.commit()
    finally:
        session.close()

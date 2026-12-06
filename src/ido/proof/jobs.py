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
review does nothing. With IDO_PAUSED (or proof switched off) the job is
cancelled before it spends anything; the only edit is the summary line,
which then says the proofs were cancelled.

No proof is ever stuck: `sweep_stale_proofs` (run by every Ido worker when
it starts and then every IDO_PROOF_SWEEP_SECONDS, see ido.queue.worker)
marks as failed every "running" row older than the budget plus a grace (its
worker was killed: OOM, SIGKILL, host restart), every "queued" row older
than that (no worker listens on the proof queue) and every "enqueue_failed"
row, and turns that PR's "proofs are running" summary line into "did not
finish". Each step is a compare-and-set, so two sweepers (or a sweeper and
a late job) never both act on one review.

Before each comment edit the PR head is read: when the PR has new commits
since the reviewed sha, the comment says "PROVEN on commit <short sha>" and
that the proof was not re-run on the newer commits (never PROVEN as if
current). When the job ends, the summary's "proofs are running" line becomes
the final count ("Proof tests finished: 2 of 3 proven.").

State lives in review.models["proof"]:
  {"enabled": True, "state": "queued" | "running" | "done" | "cancelled" |
   "failed" | "enqueue_failed", "keys": [...], "head_sha", "base_sha",
   "queued_at" / "started_at" (wall clock), ...stage meta}
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime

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
    proofs_cancelled_line,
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
# budget + 120 s) belongs to a worker that died: it counts as failed. A
# "queued" row older than it was never picked up (no proof worker).
STALE_GRACE_S = 180.0
# the proof states a sweep may close (every other state is final)
OPEN_STATES = ("queued", "running", "enqueue_failed")
STALE_ERRORS = {
    "running": "the proof worker stopped (stale run)",
    "queued": "no proof worker took the job (stale queue)",
    "enqueue_failed": "the proof job could not be queued",
}


def proof_queue_name(settings: Settings) -> str:
    """The RQ queue of proof jobs: never a review queue by default."""
    return settings.proof_queue.strip() or DEFAULT_PROOF_QUEUE


def job_budget(settings: Settings) -> float:
    return max(30.0, float(settings.proof_job_budget_seconds))


def stale_after(settings: Settings) -> float:
    """Seconds after which a "running" proof job is considered dead."""
    return job_budget(settings) + STALE_GRACE_S


def is_stale(
    meta: dict, settings: Settings, now: float, *, fallback_since: float | None = None
) -> bool:
    """True for a proof job that can no longer finish: "running" past the
    budget plus a grace (its worker died), "queued" as long (no worker took
    it), or "enqueue_failed" (it was never queued).

    `fallback_since` dates a "queued" row written before "queued_at" existed
    (the review's creation time); without either, a queued row is not stale.
    A "running" row without a start time is a dead legacy row: stale."""
    state = meta.get("state")
    default: float | None
    if state == "enqueue_failed":
        return True
    if state == "running":
        raw, default = meta.get("started_at"), 0.0
    elif state == "queued":
        raw, default = meta.get("queued_at"), fallback_since
    else:
        return False
    try:
        since = float(raw) if raw is not None else default
    except (TypeError, ValueError):
        since = default
    if since is None:
        return False
    return now - since > stale_after(settings)


def _created_ts(review: Review) -> float | None:
    created = review.created_at
    if not isinstance(created, datetime):
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=UTC)  # stored as UTC
    return created.timestamp()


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
        "queued_at": time.time(),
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
        # comments edited while the head was still the reviewed sha:
        # (finding key, comment, proof), relabelled by recheck_head if it moves
        self._current: list[tuple[str, dict, dict]] = []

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
                        if not newer:
                            self._current.append((g.external_key, comment, proof))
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

    def recheck_head(self) -> None:
        """After the last edit, read the PR head once more. When it moved while
        the job ran, relabel every comment edited as current ("PROVEN on commit
        <sha>", "not re-run on the newer commits"). An unreadable head changes
        nothing here: each of those edits saw the reviewed head just before."""
        if not self._current:
            return
        newer = self._head_now()
        if not newer or newer == UNKNOWN_HEAD:
            return
        self.stale_head = newer
        for key, comment, proof in self._current:
            labelled = {**proof, "head_sha": self.reviewed_sha, "stale_head": newer}
            body = with_proof_result(str(comment.get("body", "")), labelled)
            action = "proof_comment_relabelled"
            payload: dict = {"comment_id": comment.get("id"), "stale_head": newer}
            try:
                self.github.update_review_comment(  # type: ignore[attr-defined]
                    self.repo, int(comment["id"]), body
                )
                comment["body"] = body
            except (GitHubError, httpx.HTTPError) as exc:
                action = "proof_comment_relabel_failed"
                payload["error"] = str(exc)[:300]
            audit(
                self.session,
                actor=ACTOR,
                action=action,
                entity_type="finding",
                entity_id=key,
                job_id=self.review.review_job_id,
                payload=payload,
            )
        self._current = []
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
        if github is None:
            raise GitHubError(0, "no GitHub client for this repository")
        github.update_review(repo, number, int(review.comment_id), body)  # type: ignore[attr-defined]
        review.summary = body
    except Exception as exc:  # noqa: BLE001 - token, network, API: the summary stays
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


PAUSED_REASON = "the server is paused (IDO_PAUSED)"
OFF_REASON = "proof was switched off on this server"
_CANCELLED_WHY = {PAUSED_REASON: "the server is paused", OFF_REASON: "proof is switched off"}


def cancel_if_paused(session: Session, review: Review, settings: Settings) -> dict | None:
    """IDO_PAUSED: cancel a queued proof job before it spends or edits
    anything (like the review job). None when not paused. The caller then
    sets the summary line with `cancelled_summary` (the one edit allowed)."""
    if not settings.paused:
        return None
    meta = dict((review.models or {}).get("proof") or {})
    if meta.get("state") != "queued":
        return meta
    meta.update(state="cancelled", reason=PAUSED_REASON)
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


def cancelled_summary(session: Session, *, github: object, review: Review) -> bool:
    """A cancelled proof job's summary says so (not "running" forever).
    Idempotent: once the running line is replaced there is nothing to edit."""
    meta = dict((review.models or {}).get("proof") or {})
    if meta.get("state") != "cancelled":
        return False
    reason = str(meta.get("reason") or "")
    repo, number = _location(session, review)
    return _update_summary(
        session,
        github=github,
        review=review,
        repo=repo,
        number=number,
        line=proofs_cancelled_line(_CANCELLED_WHY.get(reason, "the job was cancelled")),
    )


def fail_if_stale(
    session: Session, review: Review, *, github: object, settings: Settings, now: float
) -> bool:
    """Mark a proof job that can no longer finish as failed and set its PR's
    summary line to "did not finish". False when it is not stale, or another
    sweeper/run changed its state first (compare-and-set: one winner)."""
    meta = dict((review.models or {}).get("proof") or {})
    state = str(meta.get("state") or "")
    if state not in OPEN_STATES or not is_stale(
        meta, settings, now, fallback_since=_created_ts(review)
    ):
        return False
    failed = {**meta, "state": "failed", "error": STALE_ERRORS[state], "swept_at": now}
    if not _transition(session, review, expect=state, meta=failed):
        return False
    audit(
        session,
        actor=ACTOR,
        action="proof_job_failed",
        entity_type="review",
        entity_id=review.id,
        job_id=review.review_job_id,
        payload={
            "error": failed["error"],
            "was": state,
            "since": meta.get("started_at") or meta.get("queued_at"),
        },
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
    return True


GitHubFor = Callable[[Session, Review], object]


def _github_for_review(session: Session, review: Review) -> object:
    from ido.review.jobs import build_github_client

    pr = session.get(PullRequest, review.pull_request_id)
    repo = session.get(Repository, pr.repository_id) if pr is not None else None
    if repo is None:
        raise LookupError(f"review {review.id} has no repository")
    return build_github_client(session, repo)


def sweep_stale_proofs(
    session: Session,
    *,
    settings: Settings | None = None,
    github_for: GitHubFor = _github_for_review,
    wall: Callable[[], float] = time.time,
    limit: int = 1000,
) -> list[int]:
    """Close every proof job that can no longer finish (see `is_stale`) and
    update its PR summary to "did not finish". Returns the review ids closed.

    Never raises for one review: a GitHub problem there leaves the state
    failed (the summary edit is audited as failed) and the sweep goes on."""
    s = settings or get_settings()
    now = wall()
    open_rows = session.scalars(
        select(Review)
        .where(Review.models[("proof", "state")].as_string().in_(OPEN_STATES))
        .order_by(Review.id)
        .limit(limit)
    ).all()
    closed: list[int] = []
    for review in open_rows:
        meta = dict((review.models or {}).get("proof") or {})
        if not is_stale(meta, s, now, fallback_since=_created_ts(review)):
            continue
        try:
            github = github_for(session, review)
        except Exception as exc:  # noqa: BLE001 - no client: still close the row
            logger.warning("proof sweep: no GitHub client for review %s: %s", review.id, exc)
            github = None
        try:
            if fail_if_stale(session, review, github=github, settings=s, now=now):
                closed.append(review.id)
        except Exception:  # noqa: BLE001 - one bad row never stops the sweep
            logger.exception("proof sweep: review %s", review.id)
            session.rollback()
    if closed:
        logger.info("proof sweep: %d stuck proof job(s) marked failed", len(closed))
    return closed


def sweep_now(settings: Settings | None = None) -> int:
    """The worker's sweep: its own short-lived engine (no pooled connection
    survives into a forked job process). Never raises."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    s = settings or get_settings()
    try:
        engine = create_engine(s.database_url, poolclass=NullPool)
    except Exception:  # noqa: BLE001
        logger.exception("proof sweep: no database")
        return 0
    try:
        with Session(engine, expire_on_commit=False) as session:
            return len(sweep_stale_proofs(session, settings=s))
    except Exception:  # noqa: BLE001 - a sweep problem never stops a worker
        logger.exception("proof sweep failed")
        return 0
    finally:
        engine.dispose()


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
    # its worker died, or it waited past budget + grace: failed, not stuck
    if fail_if_stale(session, review, github=github, settings=s, now=wall()):
        return dict((review.models or {}).get("proof") or {})
    meta = dict((review.models or {}).get("proof") or {})
    if meta.get("state") != "queued":
        return meta  # done already, running elsewhere, or never queued: idempotent
    paused = cancel_if_paused(session, review, s)
    if paused is not None:
        cancelled_summary(session, github=github, review=review)
        return dict((review.models or {}).get("proof") or {})
    if not s.proof_enabled:
        meta.update(state="cancelled", reason=OFF_REASON)
        if _transition(session, review, expect="queued", meta=meta):
            cancelled_summary(session, github=github, review=review)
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
    # the PR may have moved on after the last edit: check once more
    editor.recheck_head()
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
        pr = session.get(PullRequest, review.pull_request_id)
        repo = session.get(Repository, pr.repository_id) if pr is not None else None
        if cancel_if_paused(session, review, get_settings()) is not None:
            # paused: no model router, nothing spent; the one edit is the
            # summary line, which now says the proofs were cancelled
            if repo is not None:
                with contextlib.suppress(Exception):  # best effort: the findings stand
                    cancelled_summary(
                        session, github=build_github_client(session, repo), review=review
                    )
            return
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


def proof_workers(settings: Settings, connection: object) -> int:
    """How many live RQ workers listen on the proof queue."""
    from rq import Queue, Worker

    queue = Queue(proof_queue_name(settings), connection=connection)  # type: ignore[arg-type]
    return len(Worker.all(connection=connection, queue=queue))  # type: ignore[arg-type]


def proof_worker_warning(settings: Settings, *, connection: object | None = None) -> str:
    """'' when proof is off or a worker serves the proof queue; otherwise the
    warning `ido check-config` and /readyz show (queued proofs would wait,
    then be swept as "did not finish")."""
    if not settings.proof_enabled:
        return ""
    name = proof_queue_name(settings)
    try:
        if connection is None:
            import redis as redis_lib

            connection = redis_lib.Redis.from_url(
                settings.redis_url, socket_connect_timeout=1, socket_timeout=1
            )
        workers = proof_workers(settings, connection)
    except Exception as exc:  # noqa: BLE001 - a health check never raises
        return (
            f"IDO_PROOF_ENABLED is true but Ido could not check for a worker on the "
            f"'{name}' queue ({type(exc).__name__})"
        )
    if workers:
        return ""
    return (
        f"IDO_PROOF_ENABLED is true but no worker listens on the '{name}' queue: proof jobs "
        f'wait, then are marked "did not finish" after {int(stale_after(settings))} s. '
        f"Start one with IDO_WORKER_QUEUES={name} (docker compose --profile proof up -d, "
        "or make proof-worker)."
    )

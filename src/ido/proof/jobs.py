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

No proof is ever stuck, and a healthy proof is never swept:
`sweep_stale_proofs` (run by every Ido worker when it starts and then every
IDO_PROOF_SWEEP_SECONDS, see ido.queue.worker) closes a proof job that can
no longer finish:
  - "running" for longer than max(the job's own budget, this server's
    budget) + a grace, measured on the DATABASE clock (its worker was
    killed: OOM, SIGKILL, host restart; the RQ timeout, budget + 120 s,
    already ended any live run);
  - "queued" only when no proof worker has been alive for longer than the
    grace, or its RQ job is no longer on the proof queue (a row that is just
    waiting its turn behind other proofs is never closed);
  - "enqueue_failed" (it was never queued).
A sweep is two steps. Any worker flips the row's state in the database to
"swept" (no GitHub call: review workers stay free of GitHub work). A proof
worker then reports each "swept" row: the PR summary's "proofs are running"
line becomes "did not finish" and the state becomes "failed" (no GitHub edit
for a suspended or removed installation or tenant). Both steps are
compare-and-sets, so two sweepers never act on one review, and a sweep does
bounded work (IDO_PROOF_SWEEP_MAX_ROWS rows, IDO_PROOF_SWEEP_MAX_SECONDS).
With IDO_PAUSED the sweep does nothing at all.

Every state write the job makes after its claim is a compare-and-set on
state = 'running' (a progress write before each comment edit, then the final
"done"). When one fails, the job was swept: it makes no further GitHub edit,
so a PR never says "did not finish" and then "PROVEN".

Before each comment edit the PR head is read: when the PR has new commits
since the reviewed sha, the comment says "PROVEN on commit <short sha>" and
that the proof was not re-run on the newer commits (never PROVEN as if
current). When the job ends, the summary's "proofs are running" line becomes
the final count ("Proof tests finished: 2 of 3 proven.").

State lives in review.models["proof"]:
  {"enabled": True, "state": "queued" | "running" | "done" | "cancelled" |
   "failed" | "enqueue_failed" | "swept", "keys": [...], "head_sha",
   "base_sha", "budget_s", "queued_at" / "started_at" (database clock, epoch
   seconds), ...stage meta}
"""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import httpx
from sqlalchemy import TextClause, select, text, update
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.core.config import Settings, get_settings
from ido.db.models import Finding, Installation, PullRequest, Repository, Review
from ido.db.models_billing import Tenant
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
from ido.review.check_run import update_check_run_with_proofs
from ido.review.poster import (
    UNKNOWN_HEAD,
    comment_key,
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
        job_timeout=int(job_budget(settings)) + RQ_TIMEOUT_EXTRA_S,
        job_id=proof_rq_job_id(int(review_id)),
    )
    return str(rq_job.id)


DEFAULT_PROOF_QUEUE = "proof"
# RQ ends a proof job this long after its budget (`_enqueue_rq` job_timeout)
RQ_TIMEOUT_EXTRA_S = 120
# a "running" row older than its budget plus this belongs to a worker that
# died (RQ's timeout, budget + 120 s, ended any live run before). A "queued"
# row is closed only when no proof worker has been alive for this long, or
# its RQ job left the proof queue (and the row is at least this old).
STALE_GRACE_S = 180.0
# the states a sweep may close (every other state is final, or "swept")
OPEN_STATES = ("queued", "running", "enqueue_failed")
# flipped by a sweep in the database; a proof worker reports it on GitHub
# and moves it to "failed"
SWEPT = "swept"
# every non-final state: the partial index ix_reviews_proof_open covers them
INDEXED_STATES = (*OPEN_STATES, SWEPT)
STALE_ERRORS = {
    "running": "the proof worker stopped (stale run)",
    "queued": "no proof worker took the job (stale queue)",
    "enqueue_failed": "the proof job could not be queued",
}
# the job keeps this much of its budget for the last PR head re-check and
# the summary edit (capped at a tenth of a small budget) ...
RECHECK_RESERVE_S = 20.0
# ... and skips the re-check when RQ would end the job within this
RECHECK_MIN_S = 30.0
# rows read per page while a sweep scans the open proof states
SCAN_PAGE = 200
NO_WORKER_KEY = "ido:proof:no_worker_since"


def proof_queue_name(settings: Settings) -> str:
    """The RQ queue of proof jobs: never a review queue by default."""
    return settings.proof_queue.strip() or DEFAULT_PROOF_QUEUE


def job_budget(settings: Settings) -> float:
    return max(30.0, float(settings.proof_job_budget_seconds))


def _meta_budget(meta: dict | None) -> float | None:
    try:
        raw = (meta or {}).get("budget_s")
        return max(30.0, float(raw)) if raw is not None else None
    except (TypeError, ValueError):
        return None


def stale_after(settings: Settings, meta: dict | None = None) -> float:
    """Seconds after which a "running" proof job is considered dead: the
    larger of the budget it was queued with and this server's budget (a
    deploy may change it while the job runs), plus the grace."""
    own = _meta_budget(meta)
    budget = job_budget(settings) if own is None else max(own, job_budget(settings))
    return budget + STALE_GRACE_S


def recheck_reserve(budget: float) -> float:
    return min(RECHECK_RESERVE_S, budget / 10.0)


@dataclass(frozen=True)
class QueueView:
    """What a sweep knows about the proof queue (read once per sweep).

    `idle_s`: how long no proof worker has been alive (None: one is alive).
    `job_waiting(review_id)`: the review's RQ job is still on the proof queue
    (queued, scheduled, or taken by a worker that has not claimed it yet)."""

    idle_s: float | None
    job_waiting: Callable[[int], bool]


QueueProbe = Callable[[float], QueueView]


def is_stale(
    meta: dict,
    settings: Settings,
    now: float,
    *,
    fallback_since: float | None = None,
    review_id: int | None = None,
    queue: QueueView | None = None,
) -> bool:
    """True for a proof job that can no longer finish:
      - "running" past `stale_after` (its worker died);
      - "queued" (and older than the grace) while no proof worker has been
        alive for longer than the grace, or its RQ job is gone from the
        proof queue. Without a `queue` view (Redis unreadable, or the job
        itself asking) a queued row is never stale: it may be waiting its
        turn;
      - "enqueue_failed" (it was never queued).

    `now` and the stored times are database-clock epoch seconds.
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
        if queue is None:
            return False
        raw, default = meta.get("queued_at"), fallback_since
    else:
        return False
    try:
        since = float(raw) if raw is not None else default
    except (TypeError, ValueError):
        since = default
    if since is None:
        return False
    if state == "running":
        return now - since > stale_after(settings, meta)
    assert queue is not None
    if now - since <= STALE_GRACE_S:
        return False  # just queued (the RQ job is enqueued after the row is written)
    if queue.idle_s is not None and queue.idle_s > STALE_GRACE_S:
        return True
    return review_id is not None and not queue.job_waiting(review_id)


def db_now(session: Session) -> float:
    """The database clock, epoch seconds (every proof timestamp uses it, so a
    skewed host clock never makes a live job look stale). Postgres:
    clock_timestamp(), the real time even inside a long transaction."""
    if session.get_bind().dialect.name == "postgresql":
        sql = "SELECT EXTRACT(EPOCH FROM clock_timestamp())"
    else:
        sql = "SELECT (julianday('now') - 2440587.5) * 86400.0"
    return float(session.execute(text(sql)).scalar_one())


def proof_state_sql(dialect: str) -> str:
    """The proof-state expression exactly as ix_reviews_proof_open indexes it
    (alembic proof_0002): a query must use the same text to use the index."""
    if dialect == "postgresql":
        return "(models #>> '{proof,state}')"
    return "json_extract(models, '$.proof.state')"


def _quoted(states: tuple[str, ...]) -> str:
    return ", ".join(f"'{state}'" for state in states)  # module constants only


def _state_filter(session: Session, states: tuple[str, ...]) -> TextClause:
    """WHERE clause for proof rows in `states` that the partial index serves:
    the index predicate verbatim (so both planners match it), narrowed."""
    expr = proof_state_sql(session.get_bind().dialect.name)
    where = f"{expr} IN ({_quoted(INDEXED_STATES)})"
    if tuple(states) != INDEXED_STATES:
        where += f" AND {expr} IN ({_quoted(states)})"
    return text(where)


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
        "queued_at": db_now(session),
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

    Comments are found by the id recorded when the review was posted (the
    footer's finding key only for older reviews). Edit first;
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
        alive: Callable[[], bool] | None = None,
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
        # `alive()` is the job's compare-and-set progress write: False once the
        # job was swept, and from then on the editor makes no GitHub edit
        self._alive = alive
        self.stopped = False

    def still_alive(self) -> bool:
        if not self.stopped and self._alive is not None and not self._alive():
            self.stopped = True
            logger.warning("proof job for review %s was swept: no more edits", self.review.id)
        return not self.stopped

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
        """Finding key -> its posted inline comment. By the comment id recorded
        when the review was posted (Finding.inline_comment_id); only a finding
        without one (an older review) is matched by its comment's footer
        (``comment_key``), and never to a comment another finding owns."""
        if self._comments is None:
            self._comments = {}
            if self.review.comment_id:
                listed = self.github.list_review_comments(  # type: ignore[attr-defined]
                    self.repo, self.number, int(self.review.comment_id)
                )
                ids: dict[str, int] = {
                    key: cid
                    for key, cid in self.session.execute(
                        select(Finding.external_key, Finding.inline_comment_id).where(
                            Finding.review_id == self.review.id,
                            Finding.inline_comment_id.is_not(None),
                        )
                    ).all()
                    if cid is not None
                }
                by_id = {c.get("id"): c for c in listed}
                for key, cid in ids.items():
                    if cid in by_id:
                        self._comments[key] = by_id[cid]
                owned = set(ids.values())
                for c in listed:
                    if c.get("id") in owned:
                        continue
                    # the footer of every layout (#40, teaching, guard fallback, older)
                    footer_key = comment_key(str(c.get("body", "")))
                    if footer_key is not None and footer_key not in ids:
                        self._comments.setdefault(footer_key, c)
        return self._comments

    def apply(self, g: GatedFinding, proof: dict) -> None:
        if proof.get("status") not in ("proven", "not_proven"):
            return  # error / skipped / timeout: the comment stays as posted
        if not self.still_alive():
            return  # swept: the summary says "did not finish"; never contradict it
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

    def recheck_head(self, time_left: Callable[[], float] | None = None) -> bool:
        """After the last edit, read the PR head once more. When it moved while
        the job ran, relabel every comment edited as current ("PROVEN on commit
        <sha>", "not re-run on the newer commits"). An unreadable head changes
        nothing here: each of those edits saw the reviewed head just before.

        `time_left()` is the time until RQ ends the job: below RECHECK_MIN_S
        the re-check is skipped (or stops between relabels) and audited, so
        the job still writes its final state. False when it was skipped."""
        if not self._current:
            return True

        def short() -> bool:
            return time_left is not None and time_left() < RECHECK_MIN_S

        if short() or not self.still_alive():
            self._skipped_recheck("time is short" if not self.stopped else "swept")
            return False
        newer = self._head_now()
        if not newer or newer == UNKNOWN_HEAD:
            return True
        self.stale_head = newer
        for i, (key, comment, proof) in enumerate(self._current):
            if i and short():
                self._current = self._current[i:]
                self._skipped_recheck("time is short")
                return False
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
        return True

    def _skipped_recheck(self, why: str) -> None:
        audit(
            self.session,
            actor=ACTOR,
            action="proof_head_recheck_skipped",
            entity_type="review",
            entity_id=self.review.id,
            job_id=self.review.review_job_id,
            payload={"why": why, "comments": len(self._current)},
        )
        self.session.commit()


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
    session: Session,
    review: Review,
    *,
    settings: Settings,
    now: float,
    queue: QueueView | None = None,
) -> bool:
    """Flip a proof job that can no longer finish (see `is_stale`) to "swept"
    in the database: no GitHub call (`report_swept` makes the summary edit,
    on a proof worker). False when it is not stale, or another sweeper/run
    changed its state first (compare-and-set: one winner)."""
    meta = dict((review.models or {}).get("proof") or {})
    state = str(meta.get("state") or "")
    if state not in OPEN_STATES or not is_stale(
        meta,
        settings,
        now,
        fallback_since=_created_ts(review),
        review_id=review.id,
        queue=queue,
    ):
        return False
    swept = {**meta, "state": SWEPT, "error": STALE_ERRORS[state], "swept_at": now}
    if not _transition(session, review, expect=state, meta=swept):
        return False
    audit(
        session,
        actor=ACTOR,
        action="proof_job_failed",
        entity_type="review",
        entity_id=review.id,
        job_id=review.review_job_id,
        payload={
            "error": swept["error"],
            "was": state,
            "since": meta.get("started_at") or meta.get("queued_at"),
        },
    )
    session.commit()
    return True


def inactive_reason(session: Session, review: Review) -> str:
    """'' when Ido may still post on this review's repository; otherwise why
    not (installation or tenant suspended/removed, repository removed)."""
    pr = session.get(PullRequest, review.pull_request_id)
    repo = session.get(Repository, pr.repository_id) if pr is not None else None
    if repo is None:
        return "the repository is gone"
    if not repo.is_active:
        return "the repository was removed from the installation"
    inst = session.get(Installation, repo.installation_id)
    if inst is None or inst.status != "active":
        return f"the installation is {inst.status if inst is not None else 'gone'}"
    tenant = session.scalar(select(Tenant).where(Tenant.installation_id == inst.id))
    if tenant is not None and tenant.status != "active":
        return f"the tenant is {tenant.status}"
    return ""


GitHubFor = Callable[[Session, Review], object]


def _github_for_review(session: Session, review: Review) -> object:
    from ido.review.jobs import build_github_client

    pr = session.get(PullRequest, review.pull_request_id)
    repo = session.get(Repository, pr.repository_id) if pr is not None else None
    if repo is None:
        raise LookupError(f"review {review.id} has no repository")
    return build_github_client(session, repo)


def report_swept(session: Session, review: Review, *, github_for: GitHubFor) -> bool:
    """A "swept" row on GitHub: claim it (swept -> failed, compare-and-set,
    so one reporter), then set the PR summary line to "did not finish". A
    suspended or removed installation/tenant gets no GitHub call (audited).
    A GitHub problem is audited; the state stays failed either way."""
    meta = dict((review.models or {}).get("proof") or {})
    if meta.get("state") != SWEPT:
        return False
    if not _transition(session, review, expect=SWEPT, meta={**meta, "state": "failed"}):
        return False
    why = inactive_reason(session, review)
    if why:
        audit(
            session,
            actor=ACTOR,
            action="proof_summary_skipped_inactive",
            entity_type="review",
            entity_id=review.id,
            job_id=review.review_job_id,
            payload={"why": why},
        )
        session.commit()
        return True
    try:
        github = github_for(session, review)
    except Exception as exc:  # noqa: BLE001 - no client: audited by _update_summary
        logger.warning("proof sweep: no GitHub client for review %s: %s", review.id, exc)
        github = None
    repo, number = _location(session, review)
    _update_summary(
        session, github=github, review=review, repo=repo, number=number, line=proofs_failed_line()
    )
    return True


def _view(probe: QueueProbe | None, now: float) -> QueueView | None:
    if probe is None:
        return None
    try:
        return probe(now)
    except Exception as exc:  # noqa: BLE001 - Redis unreadable: leave queued rows alone
        logger.warning("proof sweep: cannot read the proof queue (%s): queued rows kept", exc)
        return None


def sweep_stale_proofs(
    session: Session,
    *,
    settings: Settings | None = None,
    github_for: GitHubFor = _github_for_review,
    wall: Callable[[], float] | None = None,
    probe: QueueProbe | None = None,
    edits: bool = True,
    clock: Callable[[], float] = time.monotonic,
) -> list[int]:
    """Close every proof job that can no longer finish (see `is_stale`).
    Returns the review ids flipped to "swept" by this call.

    Step 1 (any worker, database only): flip stale rows to "swept".
    Step 2 (`edits`, proof workers only): report every "swept" row on GitHub
    (`report_swept`). Bounded: at most IDO_PROOF_SWEEP_MAX_ROWS rows per
    step and IDO_PROOF_SWEEP_MAX_SECONDS in all; the rest waits for the next
    sweep. IDO_PAUSED: nothing at all (zero posts, zero writes).

    `wall` defaults to the database clock; `probe` reads the proof queue
    (no probe: queued rows are left alone). Never raises for one review."""
    s = settings or get_settings()
    if s.paused:
        return []
    started = clock()
    max_rows = max(1, int(s.proof_sweep_max_rows))
    cap = max(1.0, float(s.proof_sweep_max_seconds))

    def out_of_time() -> bool:
        return clock() - started > cap

    now = wall() if wall is not None else db_now(session)
    closed: list[int] = []
    queue: QueueView | None = None
    probed = False
    last_id = 0
    while len(closed) < max_rows and not out_of_time():
        page = session.scalars(
            select(Review)
            .where(_state_filter(session, OPEN_STATES), Review.id > last_id)
            .order_by(Review.id)
            .limit(SCAN_PAGE)
        ).all()
        if not page:
            break
        for review in page:
            if len(closed) >= max_rows or out_of_time():
                break
            last_id = review.id
            if not probed and (review.models or {}).get("proof", {}).get("state") == "queued":
                probed, queue = True, _view(probe, now)
            try:
                if fail_if_stale(session, review, settings=s, now=now, queue=queue):
                    closed.append(review.id)
            except Exception:  # noqa: BLE001 - one bad row never stops the sweep
                logger.exception("proof sweep: review %s", review.id)
                session.rollback()
    if closed:
        logger.info("proof sweep: %d stuck proof job(s) marked failed", len(closed))
    if edits:
        reported = 0
        swept = session.scalars(
            select(Review)
            .where(_state_filter(session, (SWEPT,)))
            .order_by(Review.id)
            .limit(max_rows)
        ).all()
        for review in swept:
            if out_of_time():
                break
            try:
                reported += report_swept(session, review, github_for=github_for)
            except Exception:  # noqa: BLE001
                logger.exception("proof sweep: report for review %s", review.id)
                session.rollback()
        if reported:
            logger.info("proof sweep: %d failed proof job(s) reported on GitHub", reported)
    return closed


class RedisQueueProbe:
    """`QueueProbe` on the real RQ queue. "No proof worker since" lives in
    Redis (NO_WORKER_KEY), shared by every sweeper, in database-clock time."""

    def __init__(self, settings: Settings, connection: object) -> None:
        self.settings = settings
        self.connection = connection

    def __call__(self, now: float) -> QueueView:
        conn: Any = self.connection
        if proof_workers(self.settings, conn) > 0:
            conn.delete(NO_WORKER_KEY)
            idle: float | None = None
        else:
            conn.set(NO_WORKER_KEY, repr(now), nx=True, ex=7 * 86400)
            raw = conn.get(NO_WORKER_KEY)
            try:
                idle = max(0.0, now - float(raw)) if raw is not None else 0.0
            except (TypeError, ValueError):
                idle = 0.0
        return QueueView(idle_s=idle, job_waiting=self.job_waiting)

    def job_waiting(self, review_id: int) -> bool:
        from rq.exceptions import NoSuchJobError
        from rq.job import Job, JobStatus

        try:
            job = Job.fetch(proof_rq_job_id(review_id), connection=self.connection)  # type: ignore[arg-type]
        except NoSuchJobError:
            return False
        if job.origin != proof_queue_name(self.settings):
            return False
        waiting = (JobStatus.QUEUED, JobStatus.STARTED, JobStatus.DEFERRED, JobStatus.SCHEDULED)
        return job.get_status(refresh=False) in waiting


def sweep_now(settings: Settings | None = None, *, edits: bool = True) -> int:
    """The worker's sweep: its own short-lived engine (no pooled connection
    survives into a forked job process). `edits`: this worker serves the
    proof queue and may make the GitHub edits. Never raises."""
    from sqlalchemy import create_engine
    from sqlalchemy.pool import NullPool

    s = settings or get_settings()
    if s.paused:
        return 0
    try:
        engine = create_engine(s.database_url, poolclass=NullPool)
    except Exception:  # noqa: BLE001
        logger.exception("proof sweep: no database")
        return 0
    probe: QueueProbe | None = None
    try:
        import redis as redis_lib

        probe = RedisQueueProbe(
            s, redis_lib.Redis.from_url(s.redis_url, socket_connect_timeout=2, socket_timeout=2)
        )
    except Exception:  # noqa: BLE001 - no Redis: queued rows are left alone
        logger.warning("proof sweep: no Redis connection: queued rows kept")
    try:
        with Session(engine, expire_on_commit=False) as session:
            return len(sweep_stale_proofs(session, settings=s, probe=probe, edits=edits))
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
    wall: Callable[[], float] | None = None,
    indexes: HeadIndexCache | None = None,
) -> dict:
    """Run the queued proofs of one review and update its posted comments.

    `wall` (default: the database clock) dates the claim; `clock` measures
    the budget."""
    s = settings or get_settings()
    review = session.get(Review, int(review_id))
    if review is None:
        return {"state": "missing"}

    def now() -> float:
        return wall() if wall is not None else db_now(session)

    # a re-run of a job whose worker died (a "queued" row is never stale
    # here: this job is the proof worker taking it)
    if fail_if_stale(session, review, settings=s, now=now()):
        report_swept(session, review, github_for=lambda _s, _r: github)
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
    # RQ ends this job at the budget it was QUEUED with + 120 s: never plan
    # past that, even if this server's budget is larger now
    queued_budget = _meta_budget(meta)
    budget = job_budget(s) if queued_budget is None else min(queued_budget, job_budget(s))
    start = clock()
    # claim the review: exactly one run moves it from queued to running
    claimed = {**meta, "state": "running", "started_at": now()}
    if not _transition(session, review, expect="queued", meta=claimed):
        return dict((review.models or {}).get("proof") or {})
    meta = claimed

    def alive() -> bool:
        """Every state write after the claim is a compare-and-set on
        'running': False once a sweep closed the job."""
        return _transition(session, review, expect="running", meta=meta)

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
        alive=alive,
    )
    # the stage leaves room for the head re-check and the summary edit
    deadline = start + budget - recheck_reserve(budget)
    rq_end = start + (queued_budget or budget) + RQ_TIMEOUT_EXTRA_S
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
        # swept: stop spending at once
        time_left=lambda: -1.0 if editor.stopped else deadline - clock(),
        on_result=editor.apply,
        indexes=indexes,
    )
    total = len(keys)
    # the PR may have moved on after the last edit: check once more (skipped
    # when RQ would end the job first)
    editor.recheck_head(time_left=lambda: rq_end - clock())
    final = {**meta, **{k: v for k, v in stage.items() if k != "enabled"}}
    final.update(state="done", comments_edited=editor.edited, candidates=total)
    final.pop("started_at", None)
    if editor.stale_head:
        final["stale_head"] = editor.stale_head
    if editor.stopped or not _transition(session, review, expect="running", meta=final):
        # swept while it ran: the sweep owns the summary ("did not finish")
        audit(
            session,
            actor=ACTOR,
            action="proof_job_lost_to_sweep",
            entity_type="review",
            entity_id=review.id,
            job_id=review.review_job_id,
            payload={"comments_edited": editor.edited},
        )
        session.commit()
        return dict((review.models or {}).get("proof") or {})
    proven = int(stage.get("proven") or 0)
    final["summary_updated"] = _update_summary(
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
    # the same check run, edited: "Ido: N issues, M proven" (never re-run,
    # conclusion untouched)
    final["check_run_updated"] = update_check_run_with_proofs(
        session,
        github,
        review=review,
        repo_full_name=repo,
        proven=proven,
        tried=total,
    )
    _transition(session, review, expect="done", meta=final)
    return final


def _mark_failed(session: Session, review_id: int, exc: Exception) -> bool:
    """The job raised: failed, compare-and-set on the state it was in. False
    when a sweep (or anything else) closed it first: then no GitHub edit."""
    review = session.get(Review, review_id)
    if review is None:
        return False
    meta = dict((review.models or {}).get("proof") or {})
    was = str(meta.get("state") or "")
    if was not in ("queued", "running"):
        return False
    meta.update(state="failed", error=f"{type(exc).__name__}: {exc}"[:300])
    if not _transition(session, review, expect=was, meta=meta):
        return False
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
    return True


def run_proof_job(review_id: str) -> None:
    """RQ entrypoint: one review's proofs, after its comment was posted."""
    from ido.db.session import get_session_factory
    from ido.llm.budget import BudgetGuard, budget_router
    from ido.llm.router import build_router
    from ido.proof.runtime_status import publish_runtime_check
    from ido.review.jobs import build_github_client

    # the stage checks the docker runtime again (cached 60 s): report it too
    publish_runtime_check(get_settings())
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
            if _mark_failed(session, review.id, exc) and github is not None:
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
    warning `ido check-config` shows (queued proofs would wait,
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
        f'wait, then are marked "did not finish" once no proof worker has been alive for '
        f"{int(STALE_GRACE_S)} s. "
        f"Start one with IDO_WORKER_QUEUES={name} (docker compose --profile proof up -d, "
        "or make proof-worker)."
    )

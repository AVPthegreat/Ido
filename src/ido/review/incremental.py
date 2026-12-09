"""Incremental re-review on push, per-PR re-review limits and push debounce.

Before this module every push to a pull request (`synchronize`) sent the
whole PR diff to the agents again. PR #14 stopped the repeated *comments*,
but the model still re-read, and Ido re-paid for, every unchanged hunk.

What happens now on a push (webhook-triggered jobs; a forced `/ido review`
or a manual re-analyze always gets a full review):

1. **Debounce** (`superseded_by`): a queued job whose PR already has a newer
   queued or running job is closed without a review; only the newest push is
   reviewed (the pipeline always fetches the live head anyway).
2. **Limits** (`plan_review`): at most `rereview_max_per_hour` AI reviews of
   one PR per rolling hour, and at most `rereview_max_usd_per_pr` of AI spend
   on one PR. When a limit is hit no agent runs, nothing new is posted inline,
   and one short note says the re-review is paused (once per pause).
3. **Incremental diff**: the last commit whose AI review completed (stored as
   `reviews.models["incremental"]["reviewed_sha"]`) is compared with the new
   head through the GitHub compare API. Only the PR-diff hunks that the push
   touched are reviewed. Because the hunks come from the PR diff itself (not
   from the compare diff), every anchor is a line GitHub can comment on, and
   the surrounding-code window (review/surrounding.py) shows the code around
   them. Falls back to a full review when the old commit is unreachable or
   not an ancestor (force-push, rebase), when the base branch changed
   (retargeted, or the base merged into the branch), when the compare result
   is truncated, or when the incremental diff is not smaller than the full one.
4. Earlier open findings anchored on the last reviewed commit are mapped to
   the new head's line numbers (`LineMap`) before the PR #14 repeat matching,
   and open findings on code this review did not re-read are listed in the
   summary as still open.
"""

from __future__ import annotations

import logging
import re
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.db.models import (
    AuditEvent,
    JobStatus,
    LlmSpend,
    PullRequest,
    Repository,
    Review,
    ReviewJob,
    ReviewStatus,
    utcnow,
    utcnow_naive,
)

logger = logging.getLogger("ido.incremental")

ACTOR = "ido-worker"
# Triggers that are forced: always a full review, never limited or debounced.
FORCED_TRIGGERS = {"manual"}
_SHA_RE = re.compile(r"^[0-9a-fA-F]{7,64}$")
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
COMPARE_MAX_FILES = 300  # GitHub's compare API lists at most 300 files
LAST_REVIEW_SCAN = 50
MAX_ANCHOR_MAPS = 5  # compare calls for mapping earlier findings, per review


# --------------------------------------------------------------------------- diff helpers


@dataclass
class RawHunk:
    old_start: int
    old_lines: int
    new_start: int
    new_lines: int
    text: str  # header + body, as in the patch
    body: list[str] = field(default_factory=list)

    @property
    def new_range(self) -> tuple[int, int]:
        return self.new_start, self.new_start + max(self.new_lines, 1) - 1


def split_hunks(patch: str) -> list[RawHunk]:
    """The hunks of one file's unified-diff patch, with their raw text."""
    hunks: list[RawHunk] = []
    current: RawHunk | None = None
    lines: list[str] = []
    for raw in patch.splitlines():
        m = _HUNK_RE.match(raw)
        if m:
            if current is not None:
                current.text = "\n".join(lines)
                hunks.append(current)
            current = RawHunk(
                old_start=int(m.group(1)),
                old_lines=int(m.group(2)) if m.group(2) is not None else 1,
                new_start=int(m.group(3)),
                new_lines=int(m.group(4)) if m.group(4) is not None else 1,
                text="",
            )
            lines = [raw]
            continue
        if current is None:
            continue  # preamble (--- / +++)
        lines.append(raw)
        current.body.append(raw)
    if current is not None:
        current.text = "\n".join(lines)
        hunks.append(current)
    return hunks


def changed_lines(patch: str | None) -> int:
    """Added + removed lines of one patch."""
    if not patch:
        return 0
    n = 0
    for h in split_hunks(patch):
        n += sum(1 for ln in h.body if ln[:1] in ("+", "-"))
    return n


def touched_positions(patch: str) -> set[int]:
    """New-side line numbers a push changed: every added line, and both
    neighbours of every removal point (a deletion sits between two lines)."""
    out: set[int] = set()
    for h in split_hunks(patch):
        new_line = h.new_start
        for ln in h.body:
            tag = ln[:1]
            if tag == "+":
                out.add(new_line)
                new_line += 1
            elif tag == "-":
                out.update((max(1, new_line - 1), new_line))
            elif tag == "\\":
                continue
            else:
                new_line += 1
    return out


def is_pure_rename(f: dict) -> bool:
    """A compare entry that only moved the file (no line changed)."""
    if f.get("status") != "renamed" or f.get("patch"):
        return False
    try:
        return int(f.get("changes", -1)) == 0
    except (TypeError, ValueError):
        return False


class LineMap:
    """Maps a line of the last reviewed commit to the same line at the new head.

    Built from the compare diff (old reviewed commit -> new head). A line in a
    file the push did not touch keeps its number; a line below a changed hunk
    moves by the hunk's net size; a line the push deleted maps to None.
    """

    def __init__(self, compare_files: list[dict]) -> None:
        self._hunks: dict[str, list[RawHunk] | None] = {}
        self._renamed: dict[str, str] = {}
        for f in compare_files:
            name = str(f.get("filename") or "")
            if not name:
                continue
            prev = f.get("previous_filename")
            if prev:
                self._renamed[str(prev)] = name
            if f.get("status") == "removed":
                self._hunks[name] = []
                self._renamed.setdefault(name, "")
                continue
            patch = f.get("patch")
            if patch:
                self._hunks[name] = split_hunks(patch)
            elif is_pure_rename(f):
                self._hunks[name] = []  # same content under a new path
            else:
                self._hunks[name] = None

    def path(self, path: str) -> str | None:
        """The file's path at the new head ("" or None: removed / unknown)."""
        return self._renamed.get(path, path) or None

    def line(self, path: str, line: int) -> int | None:
        new_path = self.path(path)
        if new_path is None:
            return None
        if new_path not in self._hunks:
            return line  # untouched by the push
        hunks = self._hunks[new_path]
        if hunks is None:
            return None  # changed but no patch (too large / binary): unknown
        offset = 0
        for h in hunks:
            old_end = h.old_start + h.old_lines - 1
            if h.old_lines and line > old_end:
                offset += h.new_lines - h.old_lines
                continue
            if not h.old_lines:  # pure insertion after old line `old_start`
                if line > h.old_start:
                    offset += h.new_lines
                    continue
                break
            if line < h.old_start:
                break
            # inside the hunk: walk it
            old_n, new_n = h.old_start, h.new_start
            for ln in h.body:
                tag = ln[:1]
                if tag == "+":
                    new_n += 1
                elif tag == "-":
                    if old_n == line:
                        return None
                    old_n += 1
                elif tag == "\\":
                    continue
                else:
                    if old_n == line:
                        return new_n
                    old_n += 1
                    new_n += 1
            return None
        return line + offset


def narrow_files(
    files_data: list[dict], compare_files: list[dict]
) -> tuple[list[dict], set[tuple[str, int, int]]]:
    """Keep the PR files the push touched, and mark the hunks it touched.

    Returns (GitHub file items of the touched files with ALL of their PR
    hunks, {(path, new_start, new_end)} of the touched hunks = the review
    scope). The other hunks of a touched file go to the agents as read-only
    context (a helper defined in one hunk and used in another must stay
    visible); findings may only be anchored in the touched hunks. A PR file
    the push did not touch is dropped; a pure rename touches nothing; a
    touched file whose compare entry has no patch (too large, binary) or that
    the push removed is in scope as a whole (unknown = review it).
    """
    by_name: dict[str, dict] = {}
    for f in compare_files:
        name = f.get("filename")
        if name:
            by_name[str(name)] = f
    out: list[dict] = []
    kept_ranges: set[tuple[str, int, int]] = set()
    for item in files_data:
        name = str(item.get("filename") or "")
        patch = item.get("patch")
        cmp = by_name.get(name)
        if cmp is None or not patch:
            continue
        hunks = split_hunks(patch)
        if is_pure_rename(cmp):
            keep = []
        elif not cmp.get("patch") or cmp.get("status") == "removed":
            keep = hunks
        else:
            touched = touched_positions(str(cmp["patch"]))
            keep = [h for h in hunks if any(h.new_range[0] <= p <= h.new_range[1] for p in touched)]
        if not keep:
            continue
        for h in keep:
            kept_ranges.add((name, *h.new_range))
        out.append(item)
    return out, kept_ranges


def in_scope(kept_ranges: set[tuple[str, int, int]], path: str, line: int) -> bool:
    return any(p == path and lo <= line <= hi for p, lo, hi in kept_ranges)


# --------------------------------------------------------------------------- history


@dataclass(frozen=True)
class LastReview:
    review_id: int
    reviewed_sha: str
    base_ref: str


def last_reviewed(session: Session, pull_request_id: int) -> LastReview | None:
    """The newest posted review of this PR whose AI review completed."""
    rows = session.scalars(
        select(Review)
        .where(
            Review.pull_request_id == pull_request_id,
            Review.status == ReviewStatus.posted.value,
        )
        .order_by(Review.id.desc())
        .limit(LAST_REVIEW_SCAN)
    ).all()
    for r in rows:
        models = r.models or {}
        if models.get("degraded"):
            continue  # static only / partial: the AI did not read this commit
        meta = models.get("incremental")
        if not isinstance(meta, dict) or not meta.get("reviewed_sha"):
            # a review from before incremental review (or without its record):
            # its commit_sha may not be what the AI read (head moved mid-review)
            # and cut files are unknown, so the next review is a full one
            return None
        if meta.get("truncated"):
            continue  # files over the review budget were never read by the AI
        return LastReview(
            review_id=r.id,
            reviewed_sha=str(meta["reviewed_sha"]),
            base_ref=str(meta.get("base_ref") or ""),
        )
    return None


def recent_forced_review(
    session: Session, pull_request_id: int, head_sha: str, minutes: int
) -> bool:
    """True when this head already got a forced review in the last `minutes`."""
    if minutes <= 0:
        return False
    since = utcnow_naive() - timedelta(minutes=minutes)
    rows = session.scalars(
        select(Review.models)
        .where(
            Review.pull_request_id == pull_request_id,
            Review.status == ReviewStatus.posted.value,
        )
        .order_by(Review.id.desc())
        .limit(LAST_REVIEW_SCAN)
    ).all()
    for models in rows:
        meta = (models or {}).get("incremental") if isinstance(models, dict) else None
        if not isinstance(meta, dict) or not meta.get("forced"):
            continue
        if meta.get("reviewed_sha") != head_sha:
            continue
        try:
            at = datetime.fromisoformat(str(meta.get("reviewed_at")))
        except ValueError:
            continue
        if at >= since:
            return True
    return False


def pr_ai_usage(
    session: Session, pull_request_id: int, *, exclude_job: uuid.UUID | None = None
) -> tuple[int, float]:
    """(AI reviews of this PR in the last hour, AI spend on this PR in USD).

    Counted from `llm_spend` (one row per real LLM call), so a review counts
    only when it really called a model, whatever triggered it."""
    since = utcnow_naive() - timedelta(hours=1)
    mine = [ReviewJob.pull_request_id == pull_request_id]
    if exclude_job is not None:
        mine.append(LlmSpend.review_job_id != exclude_job)
    recent = session.scalar(
        select(func.count(func.distinct(LlmSpend.review_job_id)))
        .join(ReviewJob, ReviewJob.id == LlmSpend.review_job_id)
        .where(*mine, LlmSpend.created_at >= since)
    )
    spent = session.scalar(
        select(func.coalesce(func.sum(LlmSpend.cost_usd), 0.0))
        .join(ReviewJob, ReviewJob.id == LlmSpend.review_job_id)
        .where(*mine)
    )
    return int(recent or 0), float(spent or 0.0)


def avg_review_cost(session: Session, pull_request_id: int) -> float:
    """Average AI cost of this PR's earlier reviews (0 when none)."""
    rows = session.execute(
        select(func.sum(LlmSpend.cost_usd))
        .join(ReviewJob, ReviewJob.id == LlmSpend.review_job_id)
        .where(ReviewJob.pull_request_id == pull_request_id)
        .group_by(LlmSpend.review_job_id)
    ).all()
    costs = [float(c or 0.0) for (c,) in rows if c]
    return sum(costs) / len(costs) if costs else 0.0


def avg_full_review_cost(session: Session, pull_request_id: int) -> float:
    """Average AI cost of this PR's earlier FULL reviews (falls back to all
    reviews when none is recorded as full); 0 when nothing was spent."""
    job_ids = []
    for job_id, models in session.execute(
        select(Review.review_job_id, Review.models)
        .where(Review.pull_request_id == pull_request_id)
        .order_by(Review.id.desc())
        .limit(LAST_REVIEW_SCAN)
    ).all():
        meta = (models or {}).get("incremental") if isinstance(models, dict) else None
        if isinstance(meta, dict) and meta.get("mode") == "full":
            job_ids.append(job_id)
    if not job_ids:
        return avg_review_cost(session, pull_request_id)
    rows = session.execute(
        select(func.sum(LlmSpend.cost_usd))
        .where(LlmSpend.review_job_id.in_(job_ids))
        .group_by(LlmSpend.review_job_id)
    ).all()
    costs = [float(c or 0.0) for (c,) in rows if c]
    return sum(costs) / len(costs) if costs else 0.0


# Namespace of the per-PR "review start" advisory lock (any fixed int4; keeps it
# apart from other advisory locks on the same database).
_START_LOCK_NS = 0x1D0_5EA
_local_locks: dict[int, threading.Lock] = {}
_local_locks_guard = threading.Lock()


@contextmanager
def review_start_lock(session: Session, pull_request_id: int) -> Iterator[None]:
    """Serialize the "start a review job" decision of one PR (review of PR #47).

    Marking a job running and deciding whether it defers (``superseded_by``) must
    be ONE step per PR, or two same-head jobs starting together can each defer to
    the other (RQ says "started" while the row still says "queued") and the head
    is never reviewed. Under this lock, whoever is already running when a job
    takes the lock started first, and it wins.

    Postgres: ``pg_advisory_xact_lock``, held until the caller's COMMIT (the
    caller must commit inside the ``with`` block). Other databases (sqlite in
    tests and local dev, always a single process): a process-local lock per PR,
    held for the ``with`` block. Not a cross-process lock; production is Postgres.
    """
    bind = session.get_bind()
    if bind.dialect.name == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(:ns, :pr)"),
            {"ns": _START_LOCK_NS, "pr": int(pull_request_id) & 0x7FFFFFFF},
        )
        yield
        return
    with _local_locks_guard:
        lock = _local_locks.setdefault(int(pull_request_id), threading.Lock())
    with lock:
        yield


def superseded_by(session: Session, job: ReviewJob) -> ReviewJob | None:
    """A queued/running job of the same PR that makes `job` redundant. Call it
    under ``review_start_lock`` right after marking `job` running.

    Debounce: a push-triggered job defers to any newer job on ANOTHER head; a
    forced job (manual re-analyze, `/ido review` by a writer) defers only to a
    newer forced job. Only jobs enqueued within IDO_REVIEW_DEBOUNCE_MINUTES count:
    a job that never ran (queue lost it) or hangs must not keep the newest head
    unreviewed.

    Same head: first to start wins (``_running_same_head``). Same-head jobs are
    never debounce candidates: a queued same-head job (even one RQ already
    reports "started") has not taken the start lock yet, so it will defer to this
    one, never the other way round.
    """
    from ido.core.config import get_settings

    window = get_settings().review_debounce_minutes
    db_now = session.scalar(select(func.now()))
    if not isinstance(db_now, datetime):
        db_now = utcnow_naive()
    conditions = [
        ReviewJob.pull_request_id == job.pull_request_id,
        ReviewJob.id != job.id,
        ReviewJob.status.in_((JobStatus.queued.value, JobStatus.running.value)),
        ReviewJob.enqueued_at > job.enqueued_at,
        ReviewJob.enqueued_at >= db_now - timedelta(minutes=max(window, 1)),
    ]
    if job.trigger in FORCED_TRIGGERS:
        conditions.append(ReviewJob.trigger.in_(FORCED_TRIGGERS))
    candidates = session.scalars(
        select(ReviewJob)
        .where(*conditions)
        .order_by(ReviewJob.enqueued_at.desc())
        .limit(5)
        .execution_options(populate_existing=True)
    ).all()
    # Redis is read while the per-PR start lock and the transaction are held:
    # every status read shares one short deadline (a slow or dead Redis costs
    # at most REDIS_BUDGET_SECONDS here, not seconds per candidate)
    deadline = time.monotonic() + REDIS_BUDGET_SECONDS
    for newer in candidates:
        if job.commit_sha and newer.commit_sha == job.commit_sha:
            continue  # same head: decided by start order below, never by enqueue order
        # a running job is real; a queued row must also be in the queue
        # (saved-but-never-queued when Redis was down = it will never run)
        if newer.status == JobStatus.running.value:
            return newer
        left = deadline - time.monotonic()
        if left > 0.01 and queued_in_redis(newer.id, timeout=left):
            return newer
        # budget spent: not confirmed, so this job reviews (when in doubt, review)
    return _running_same_head(session, job, db_now)


def _running_same_head(session: Session, job: ReviewJob, db_now: datetime) -> ReviewJob | None:
    """Another job of the same PR already RUNNING on the same head (red team
    finding: a duplicate delivery or a `/ido review` picked up by a second worker
    while the first review runs would call the model twice and post twice).

    Exactly one of two concurrent same-head jobs reviews: the one that started
    first, i.e. the one already running when this job took ``review_start_lock``
    (lock order, not wall clocks: two workers' clocks can disagree). The other
    closes and leaves a `job_deferred_to` marker, so it is re-queued if the winner
    dies (`requeue_superseded`). A running row older than the job timeout is a
    dead worker's leftover and does not count; a forced job defers only to a
    forced one (same rule as the debounce)."""
    from ido.core.config import get_settings

    if job.started_at is None or not job.commit_sha:
        return None
    stale = db_now - timedelta(seconds=max(get_settings().job_timeout_seconds, 60))
    conditions = [
        ReviewJob.pull_request_id == job.pull_request_id,
        ReviewJob.id != job.id,
        ReviewJob.status == JobStatus.running.value,
        ReviewJob.commit_sha == job.commit_sha,
        ReviewJob.started_at.is_not(None),
        ReviewJob.started_at >= stale,
    ]
    if job.trigger in FORCED_TRIGGERS:
        conditions.append(ReviewJob.trigger.in_(FORCED_TRIGGERS))
    return session.scalars(
        select(ReviewJob)
        .where(*conditions)
        .order_by(ReviewJob.started_at)
        .limit(1)
        .execution_options(populate_existing=True)
    ).first()


REDIS_BUDGET_SECONDS = 0.5  # total Redis time of one superseded_by call


def queued_in_redis(job_id: uuid.UUID | str, *, timeout: float = REDIS_BUDGET_SECONDS) -> bool:
    """True when the review job is waiting (or retrying) in the RQ queue.
    Any error answers False: when in doubt, the caller reviews instead.
    `timeout` bounds connect + read together (each gets half)."""
    try:
        import redis as redis_lib
        from rq.job import Job

        from ido.core.config import get_settings
        from ido.queue.enqueue import review_rq_job_id

        half = max(timeout, 0.01) / 2
        conn = redis_lib.Redis.from_url(
            get_settings().redis_url, socket_timeout=half, socket_connect_timeout=half
        )
        rq_job = Job.fetch(review_rq_job_id(str(job_id)), connection=conn)
        return str(rq_job.get_status()) in {"queued", "scheduled", "deferred", "started"}
    except Exception:  # noqa: BLE001 - Redis down / unknown job: not confirmed
        return False


def requeue_superseded(session: Session, dead: ReviewJob) -> ReviewJob | None:
    """The newer job that older pushes deferred to died: review the PR's
    latest head once, so it is never left unreviewed."""
    deferred = session.scalar(
        select(AuditEvent.id).where(
            AuditEvent.action == "job_deferred_to",
            AuditEvent.entity_type == "review_job",
            AuditEvent.entity_id == str(dead.id),
        )
    )
    if deferred is None:
        return None
    done = session.scalar(
        select(AuditEvent.id).where(
            AuditEvent.action == "superseded_requeued",
            AuditEvent.entity_type == "review_job",
            AuditEvent.entity_id == str(dead.id),
        )
    )
    if done is not None:
        return None
    pr = session.get(PullRequest, dead.pull_request_id)
    if pr is None:
        return None
    from ido.queue.enqueue import enqueue_review_job

    job = ReviewJob(pull_request_id=pr.id, trigger="retry", commit_sha=pr.head_sha)
    session.add(job)
    session.flush()
    audit(
        session,
        actor=ACTOR,
        action="superseded_requeued",
        entity_type="review_job",
        entity_id=dead.id,
        job_id=job.id,
        payload={"new_job_id": str(job.id), "commit_sha": pr.head_sha},
    )
    session.commit()
    try:
        enqueue_review_job(str(job.id))
    except Exception:  # noqa: BLE001 - never leave a "queued" row that will not run
        logger.exception("could not enqueue the re-queued review %s", job.id)
        job.status = JobStatus.failed.value
        job.error = "could not enqueue (queue unavailable)"
        job.finished_at = utcnow()
        session.commit()
        return None
    return job


# --------------------------------------------------------------------------- the plan


@dataclass
class ReviewPlan:
    mode: str  # "full" | "incremental" | "skip"
    reason: str
    files_data: list[dict]
    forced: bool = False
    base_sha: str = ""  # last reviewed commit (incremental)
    base_ref: str = ""  # the PR's base branch now
    # "unchanged" | "nothing_new" | "forced_recent" | "limit_hourly" | "limit_budget"
    skip_kind: str = ""
    note: str = ""  # public text (pause note / incremental line in the summary)
    prompt_scope: str = ""  # trusted scope line for the agents (incremental)
    full_lines: int = 0
    sent_lines: int = 0  # changed lines sent to the agents (scope + read-only context)
    reviewed_lines: int = 0  # changed lines in scope (findings may be anchored there)
    line_map: LineMap | None = None
    kept_ranges: set[tuple[str, int, int]] = field(default_factory=set)
    carried: list[tuple[str, str, int, str]] = field(default_factory=list)
    saved_usd_estimate: float = 0.0
    saved_cap_usd: float = 0.0  # the PR's average full-review cost
    # line maps for earlier findings, one per anchor commit (cached)
    head_sha: str = ""
    repo_full_name: str = ""
    github: Any = None
    _maps: dict[str, LineMap | None] = field(default_factory=dict)

    def _map_for(self, anchor_sha: str) -> LineMap | None:
        if anchor_sha in self._maps:
            return self._maps[anchor_sha]
        lm: LineMap | None = None
        if (
            self.github is not None
            and len(self._maps) < MAX_ANCHOR_MAPS
            and _SHA_RE.match(anchor_sha)
            and _SHA_RE.match(self.head_sha)
        ):
            try:
                cmp = self.github.compare_commits(self.repo_full_name, anchor_sha, self.head_sha)
                if (
                    str(cmp.get("status") or "") == "ahead"
                    and len(cmp.get("files") or []) < COMPARE_MAX_FILES
                ):
                    lm = LineMap(list(cmp.get("files") or []))
            except Exception:  # noqa: BLE001 - unmapped: keep the stored line
                lm = None
        self._maps[anchor_sha] = lm
        return lm

    def locate(self, path: str, anchor_sha: str, line: int) -> tuple[str, int] | None:
        """(path, line) at the new head of an earlier finding anchored on
        `anchor_sha`. None: the push deleted that line or file. When no map
        can be built (history rewritten, compare failed), the stored location
        is kept."""
        if not anchor_sha or anchor_sha == self.head_sha:
            return path, line
        if anchor_sha == self.base_sha and self.line_map is not None:
            lm: LineMap | None = self.line_map
        else:
            lm = self._map_for(anchor_sha)
        if lm is None:
            return path, line
        new_path = lm.path(path)
        new_line = lm.line(path, line)
        if new_path is None or new_line is None:
            return None
        return new_path, new_line

    def map_earlier(self, path: str, anchor_sha: str, line: int) -> int | None:
        loc = self.locate(path, anchor_sha, line)
        return None if loc is None else loc[1]

    def meta(self, *, reviewed_sha: str, cost_usd: float = 0.0) -> dict[str, Any]:
        """`reviews.models["incremental"]`: what was reviewed and what it saved."""
        saved = self.saved_usd_estimate
        if self.mode == "incremental" and self.sent_lines and cost_usd > 0:
            # estimate: cost scales with the changed lines sent, capped at what
            # a full review of this PR has cost on average (never 999x)
            ratio = self.full_lines / self.sent_lines
            saved = max(0.0, cost_usd * (ratio - 1.0))
            saved = min(saved, self.saved_cap_usd) if self.saved_cap_usd > 0 else 0.0
        if self.skip_kind.startswith("limit_"):
            saved = 0.0  # a paused review is not a saving: the work was not done
        return {
            "mode": self.mode,
            "reason": self.reason,
            "forced": self.forced,
            "reviewed_sha": reviewed_sha,
            "reviewed_at": utcnow_naive().isoformat(),
            "since_sha": self.base_sha or None,
            "base_ref": self.base_ref,
            "full_changed_lines": self.full_lines,
            "sent_changed_lines": self.sent_lines,
            "reviewed_changed_lines": self.reviewed_lines,
            "skip": self.skip_kind or None,
            "saved_usd_estimate": round(saved, 6),
        }


def _limits(settings: Any, cfg: Any) -> tuple[int, float]:
    """Effective (max AI reviews per PR per hour, max USD per PR).

    `.ido.yml` can only tighten the operator's limits, never loosen them: a
    pull request's repository must not be able to switch the cost guard off.
    0 means "no limit"."""

    def tighter(server: float, repo: float | None) -> float:
        if repo is None or repo <= 0:
            return server
        if server <= 0:
            return repo
        return min(server, repo)

    per_hour = int(tighter(settings.rereview_max_per_hour, cfg.rereview_max_per_hour))
    per_pr = float(tighter(settings.rereview_max_usd_per_pr, cfg.rereview_max_usd_per_pr))
    return per_hour, per_pr


def _short(sha: str) -> str:
    return sha[:7]


def _skip(plan: ReviewPlan, kind: str, reason: str, note: str = "") -> ReviewPlan:
    plan.mode = "skip"
    plan.skip_kind = kind
    plan.reason = reason
    plan.note = note
    plan.files_data = []
    return plan


def _full(plan: ReviewPlan, reason: str) -> ReviewPlan:
    plan.mode = "full"
    plan.reason = reason
    return plan


def plan_review(
    session: Session,
    *,
    job: ReviewJob,
    pull_request: PullRequest,
    repository: Repository,
    github: Any,
    cfg: Any,
    pr_data: dict,
    files_data: list[dict],
) -> ReviewPlan:
    """Decide full / incremental / skip for this job. Never raises: any
    unexpected error falls back to a full review (the old behaviour)."""
    from ido.core.config import get_settings

    settings = get_settings()
    full_lines = sum(changed_lines(f.get("patch")) for f in files_data)
    head_sha = str((pr_data.get("head") or {}).get("sha") or pull_request.head_sha)

    def fresh() -> ReviewPlan:
        return ReviewPlan(
            mode="full",
            reason="first review",
            files_data=files_data,
            forced=job.trigger in FORCED_TRIGGERS,
            base_ref=str((pr_data.get("base") or {}).get("ref") or ""),
            full_lines=full_lines,
            sent_lines=full_lines,
            reviewed_lines=full_lines,
            head_sha=head_sha,
            repo_full_name=repository.full_name,
            github=github,
        )

    plan = fresh()
    try:
        # a savepoint: a failed read rolls back only itself, never the review's
        # pending work (on Postgres a failed statement poisons the transaction)
        with session.begin_nested():
            if plan.forced:
                if recent_forced_review(
                    session, pull_request.id, head_sha, settings.forced_review_cooldown_minutes
                ):
                    plan.saved_usd_estimate = avg_full_review_cost(session, pull_request.id)
                    return _skip(
                        plan,
                        "forced_recent",
                        f"head {_short(head_sha)} already got a forced review in the last "
                        f"{settings.forced_review_cooldown_minutes} minutes",
                    )
                return _full(plan, "forced (manual re-analyze or /ido review by a writer)")
            return _plan_limited(session, plan, job, pull_request, cfg, settings)
    except Exception:  # noqa: BLE001 - planning must never fail a review
        logger.exception("incremental planning failed; reviewing the full diff")
        return _full(fresh(), "planning error")


def _plan_limited(
    session: Session,
    plan: ReviewPlan,
    job: ReviewJob,
    pull_request: PullRequest,
    cfg: Any,
    settings: Any,
) -> ReviewPlan:
    head_sha = plan.head_sha
    prev = last_reviewed(session, pull_request.id)
    base_changed = bool(
        prev is not None and prev.base_ref and plan.base_ref and prev.base_ref != plan.base_ref
    )

    # nothing new: this exact head was already reviewed against the same base
    if prev is not None and prev.reviewed_sha == head_sha and not base_changed:
        plan.saved_usd_estimate = avg_full_review_cost(session, pull_request.id)
        return _skip(plan, "unchanged", f"head {_short(head_sha)} already reviewed")

    # per-PR limits (static analysis and the global caps are separate)
    per_hour, per_pr_usd = _limits(settings, cfg)
    if per_hour > 0 or per_pr_usd > 0:
        recent, spent = pr_ai_usage(session, pull_request.id, exclude_job=job.id)
        if per_hour > 0 and recent >= per_hour:
            return _skip(
                plan,
                "limit_hourly",
                f"{recent} AI reviews of this PR in the last hour (limit {per_hour})",
                f"this pull request had {recent} AI reviews in the last hour "
                f"(limit {per_hour} per hour). New pushes are not reviewed until the hour "
                "passes; the next review then covers every change since the last one.",
            )
        if per_pr_usd > 0 and spent >= per_pr_usd:
            return _skip(
                plan,
                "limit_budget",
                f"${spent:.4f} spent on this PR (limit ${per_pr_usd:.2f})",
                f"the AI budget for this pull request (${per_pr_usd:.2f}) is spent. "
                "New pushes are not reviewed by AI.",
            )

    incremental_on = settings.incremental_review and cfg.incremental is not False
    if prev is None:
        return _full(plan, "first review (or no incremental record of the last one)")
    if base_changed:
        return _full(plan, f"base branch changed ({prev.base_ref} -> {plan.base_ref})")
    if not incremental_on:
        return _full(plan, "incremental review turned off")
    if not (_SHA_RE.match(prev.reviewed_sha) and _SHA_RE.match(head_sha)):
        return _full(plan, "unusable commit id")
    try:
        cmp = plan.github.compare_commits(plan.repo_full_name, prev.reviewed_sha, head_sha)
    except Exception as exc:  # noqa: BLE001 - 404/422: the old commit is gone
        return _full(
            plan,
            f"last reviewed commit {_short(prev.reviewed_sha)} unreachable ({type(exc).__name__})",
        )
    status = str(cmp.get("status") or "")
    if status != "ahead":
        return _full(
            plan,
            f"history rewritten since {_short(prev.reviewed_sha)} (force-push or rebase; "
            f"compare status {status or 'unknown'})",
        )
    commits = cmp.get("commits") or []
    total_commits = int(cmp.get("total_commits") or len(commits))
    if total_commits > len(commits):
        return _full(plan, "too many commits since the last review to inspect")
    if any(len(c.get("parents") or []) > 1 for c in commits):
        return _full(plan, "base branch merged into the PR branch since the last review")
    cmp_files = list(cmp.get("files") or [])
    if len(cmp_files) >= COMPARE_MAX_FILES:
        return _full(plan, "compare result truncated (300 files)")
    inc_lines = sum(changed_lines(f.get("patch")) for f in cmp_files)
    if inc_lines > plan.full_lines:
        return _full(plan, "incremental diff larger than the full diff")

    sent, kept = narrow_files(plan.files_data, cmp_files)
    plan.base_sha = prev.reviewed_sha
    plan.line_map = LineMap(cmp_files)
    plan._maps[prev.reviewed_sha] = plan.line_map
    if not sent:
        plan.saved_usd_estimate = avg_full_review_cost(session, pull_request.id)
        return _skip(
            plan,
            "nothing_new",
            f"no reviewable change inside the PR diff since {_short(prev.reviewed_sha)}",
        )
    sent_lines = sum(changed_lines(f.get("patch")) for f in sent)
    if sent_lines >= plan.full_lines:
        # every PR file was touched: the agents would read the whole diff anyway
        return _full(plan, "the push touched every file of the PR")
    in_scope_lines = sum(
        changed_lines(h.text)
        for f in sent
        for h in split_hunks(str(f.get("patch") or ""))
        if (str(f.get("filename")), *h.new_range) in kept
    )
    plan.mode = "incremental"
    plan.files_data = sent
    # scope = every PR hunk of a touched file: a bug the push caused in an
    # unchanged caller in another hunk must be reportable (repeats and
    # learnings stop duplicates of earlier findings)
    plan.kept_ranges = {
        (str(f.get("filename")), *h.new_range)
        for f in sent
        for h in split_hunks(str(f.get("patch") or ""))
    }
    plan.sent_lines = sent_lines
    plan.reviewed_lines = in_scope_lines
    plan.saved_cap_usd = avg_full_review_cost(session, pull_request.id)
    plan.reason = f"changes since {_short(prev.reviewed_sha)}"
    plan.note = (
        f"Incremental review: only the hunks changed since `{_short(prev.reviewed_sha)}` "
        f"({in_scope_lines} of {plan.full_lines} changed lines) were reviewed; the rest of "
        "the PR was reviewed on earlier commits."
    )
    ranges = ", ".join(f"{p}:{lo}-{hi}" for p, lo, hi in sorted(kept))
    plan.prompt_scope = (
        f"Review scope (incremental review): since the last reviewed commit "
        f"{_short(prev.reviewed_sha)} this push changed only these diff hunks: {ranges}. "
        "Focus on those hunks. The other hunks of these files were already reviewed on earlier "
        "commits: use them to understand the change (a helper defined or a caller changed "
        "there is real), and report a finding there only when this push broke that code (for "
        "example a caller that no longer matches a changed function). Do not report code as "
        "missing when it is defined outside the diff."
    )
    plan.carried = _carried_open(session, plan, pull_request.id, head_sha)
    return plan


def _carried_open(
    session: Session, plan: ReviewPlan, pull_request_id: int, head_sha: str
) -> list[tuple[str, str, int, str]]:
    """Open earlier findings on code this incremental review did not re-read,
    at their new-head location, for the summary's "still open" list."""
    from ido.verify.repeats import open_posted_findings

    try:
        with session.begin_nested():
            earlier = open_posted_findings(
                session, pull_request_id=pull_request_id, exclude_commit=head_sha
            )
    except Exception:  # noqa: BLE001 - the list is informational
        logger.exception("carried-over findings lookup failed")
        return []
    out: list[tuple[str, str, int, str]] = []
    for e in earlier:
        loc = plan.locate(e.file_path, e.anchor_sha, e.line_start)
        if loc is None:
            continue  # the push removed that line: re-checked or gone
        path, line = loc
        if in_scope(plan.kept_ranges, path, line):
            continue  # re-read by this review: the repeat logic decides
        out.append((e.external_key, path, line, e.title))
    return out


def remap_earlier(plan: ReviewPlan | None) -> Callable[[Any], Any] | None:
    """For verify.repeats: an EarlierFinding moved to its new-head location
    (a line map per anchor commit, cached on the plan)."""
    if plan is None or plan.github is None:
        return None

    def _map(e: Any) -> Any:
        loc = plan.locate(e.file_path, e.anchor_sha, e.line_start)
        if loc is None:
            return e
        return replace(e, file_path=loc[0], line_start=loc[1])

    return _map


def apply_incremental_scope(plan: ReviewPlan, findings: list[Any]) -> int:
    """Incremental review: reject gate-passed findings anchored outside the
    PR hunks of the files this push touched (a safety net: the agents only
    see those files). Returns how many were rejected."""
    if plan.mode != "incremental":
        return 0
    from ido.db.models import CheckResult
    from ido.verify.gate import CheckRecord

    n = 0
    for g in findings:
        if not g.passed or in_scope(plan.kept_ranges, g.draft.file_path, g.draft.line_start):
            continue
        g.gate_status = "rejected"
        g.rejection_reason = "outside the files changed by this push (incremental review)"
        g.checks.append(
            CheckRecord("incremental_scope", CheckResult.fail, {"since_sha": plan.base_sha})
        )
        n += 1
    return n


def merge_still_open(
    repeats_lines: list[tuple[str, str, int, str]], carried: list[tuple[str, str, int, str]]
) -> list[tuple[str, str, int, str]]:
    seen = {k for k, _, _, _ in repeats_lines}
    return list(repeats_lines) + [c for c in carried if c[0] not in seen]


# --------------------------------------------------------------------------- skipping


def skip_review(
    session: Session,
    *,
    job: ReviewJob,
    pull_request: PullRequest,
    repository: Repository,
    github: Any,
    plan: ReviewPlan,
    post: bool,
) -> Any:
    """Close a job without any agent: store a skipped review, audit it, and
    for a limit post one short note per pause (never inline comments)."""
    from ido.github.sanitize import sanitize_comment
    from ido.review.pipeline import PipelineResult

    head_sha = pull_request.head_sha
    summary = ""
    if plan.skip_kind.startswith("limit_"):
        summary = (
            "## Ido review\n\n> ⏸️ Re-review paused: " + plan.note + "\n\n"
            "Comment `/ido review` to force a full review (PR author or repository writers)."
        )
    else:
        summary = f"Review skipped: {plan.reason}"
    review = Review(
        review_job_id=job.id,
        pull_request_id=pull_request.id,
        commit_sha=head_sha,
        summary=summary,
        models={"incremental": plan.meta(reviewed_sha="")},
        status=ReviewStatus.skipped.value,
    )
    session.add(review)
    job.status = JobStatus.succeeded.value
    job.finished_at = utcnow()
    session.flush()
    audit(
        session,
        actor=ACTOR,
        action=f"rereview_{plan.skip_kind}",
        entity_type="pull_request",
        entity_id=pull_request.id,
        job_id=job.id,
        payload={
            "reason": plan.reason,
            "head_sha": head_sha,
            "review_id": review.id,
            "saved_usd_estimate": round(plan.saved_usd_estimate, 6),
        },
    )
    session.commit()
    if post and plan.skip_kind.startswith("limit_") and not _pause_noted(session, pull_request.id):
        try:
            github.post_issue_comment(
                repository.full_name, pull_request.number, sanitize_comment(summary)
            )
            audit(
                session,
                actor=ACTOR,
                action="rereview_paused_note",
                entity_type="pull_request",
                entity_id=pull_request.id,
                job_id=job.id,
                payload={"kind": plan.skip_kind},
            )
            session.commit()
        except Exception:  # noqa: BLE001 - the note is best effort; the job is done
            logger.exception("could not post the re-review pause note")
            session.rollback()
    return PipelineResult(review_id=review.id, summary=summary)


def _pause_noted(session: Session, pull_request_id: int) -> bool:
    """True when a pause note was already posted after the last AI review."""
    last_note = session.scalar(
        select(func.max(AuditEvent.id)).where(
            AuditEvent.action == "rereview_paused_note",
            AuditEvent.entity_type == "pull_request",
            AuditEvent.entity_id == str(pull_request_id),
        )
    )
    if last_note is None:
        return False
    review_ids = [
        str(rid)
        for rid in session.scalars(
            select(Review.id)
            .where(
                Review.pull_request_id == pull_request_id,
                Review.status == ReviewStatus.posted.value,
            )
            .order_by(Review.id.desc())
            .limit(LAST_REVIEW_SCAN)
        )
    ]
    if not review_ids:
        return True
    last_review = session.scalar(
        select(func.max(AuditEvent.id)).where(
            AuditEvent.action == "review_posted",
            AuditEvent.entity_type == "review",
            AuditEvent.entity_id.in_(review_ids),
        )
    )
    return last_review is None or last_note > last_review

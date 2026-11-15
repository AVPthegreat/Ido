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
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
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
            self._hunks[name] = split_hunks(patch) if patch else None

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
    """Keep only the PR-diff hunks the push touched.

    Returns (narrowed GitHub file items, {(path, new_start, new_end)} of the
    kept hunks). A PR file the push did not touch is dropped; a touched file
    whose compare entry has no patch (too large, binary, a pure rename) or
    that the push removed keeps all of its PR hunks (unknown = review it).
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
        if not cmp.get("patch") or cmp.get("status") == "removed":
            keep = hunks
        else:
            touched = touched_positions(str(cmp["patch"]))
            keep = [h for h in hunks if any(h.new_range[0] <= p <= h.new_range[1] for p in touched)]
        if not keep:
            continue
        for h in keep:
            kept_ranges.add((name, *h.new_range))
        new_patch = "\n".join(h.text for h in keep) + "\n"
        out.append({**item, "patch": new_patch})
    return out, kept_ranges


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
        meta = models.get("incremental") or {}
        if meta.get("truncated"):
            continue  # files over the review budget were never read by the AI
        sha = str(meta.get("reviewed_sha") or r.commit_sha or "")
        if sha:
            return LastReview(
                review_id=r.id, reviewed_sha=sha, base_ref=str(meta.get("base_ref") or "")
            )
    return None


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


def superseded_by(session: Session, job: ReviewJob) -> ReviewJob | None:
    """A newer queued/running job of the same PR, when `job` may be debounced.

    Forced jobs (manual / `/ido review` by the author or a writer) always run.
    """
    if job.trigger in FORCED_TRIGGERS:
        return None
    return session.scalar(
        select(ReviewJob)
        .where(
            ReviewJob.pull_request_id == job.pull_request_id,
            ReviewJob.id != job.id,
            ReviewJob.status.in_((JobStatus.queued.value, JobStatus.running.value)),
            ReviewJob.enqueued_at > job.enqueued_at,
        )
        .order_by(ReviewJob.enqueued_at.desc())
        .limit(1)
    )


# --------------------------------------------------------------------------- the plan


@dataclass
class ReviewPlan:
    mode: str  # "full" | "incremental" | "skip"
    reason: str
    files_data: list[dict]
    forced: bool = False
    base_sha: str = ""  # last reviewed commit (incremental)
    base_ref: str = ""  # the PR's base branch now
    skip_kind: str = ""  # "unchanged" | "nothing_new" | "limit_hourly" | "limit_budget"
    note: str = ""  # public text (pause note / incremental line in the summary)
    full_lines: int = 0
    reviewed_lines: int = 0
    line_map: LineMap | None = None
    kept_ranges: set[tuple[str, int, int]] = field(default_factory=set)
    carried: list[tuple[str, str, int, str]] = field(default_factory=list)
    saved_usd_estimate: float = 0.0

    def map_earlier(self, path: str, anchor_sha: str, line: int) -> int | None:
        """New-head line of an earlier finding anchored on the last reviewed
        commit; other anchors (older commits) keep their stored line."""
        if self.line_map is None or not anchor_sha or anchor_sha != self.base_sha:
            return line
        return self.line_map.line(path, line)

    def meta(self, *, reviewed_sha: str, cost_usd: float = 0.0) -> dict[str, Any]:
        """`reviews.models["incremental"]`: what was reviewed and what it saved."""
        saved = self.saved_usd_estimate
        if self.mode == "incremental" and self.reviewed_lines and cost_usd > 0:
            # estimate: cost scales with the changed lines sent; an upper bound,
            # since the prompt's fixed part does not shrink
            ratio = self.full_lines / self.reviewed_lines
            saved = max(0.0, cost_usd * (ratio - 1.0))
        return {
            "mode": self.mode,
            "reason": self.reason,
            "forced": self.forced,
            "reviewed_sha": reviewed_sha,
            "since_sha": self.base_sha or None,
            "base_ref": self.base_ref,
            "full_changed_lines": self.full_lines,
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
    plan = ReviewPlan(
        mode="full",
        reason="first review",
        files_data=files_data,
        forced=job.trigger in FORCED_TRIGGERS,
        base_ref=str((pr_data.get("base") or {}).get("ref") or ""),
        full_lines=full_lines,
        reviewed_lines=full_lines,
    )
    if plan.forced:
        plan.reason = "forced (manual or /ido review)"
        return plan
    try:
        # a savepoint: a failed read rolls back only itself, never the review's
        # pending work (on Postgres a failed statement poisons the transaction)
        with session.begin_nested():
            return _plan_limited(
                session, plan, job, pull_request, repository, github, cfg, pr_data, settings
            )
    except Exception:  # noqa: BLE001 - planning must never fail a review
        logger.exception("incremental planning failed; reviewing the full diff")
        return ReviewPlan(
            mode="full",
            reason="planning error",
            files_data=files_data,
            base_ref=plan.base_ref,
            full_lines=full_lines,
            reviewed_lines=full_lines,
        )


def _plan_limited(
    session: Session,
    plan: ReviewPlan,
    job: ReviewJob,
    pull_request: PullRequest,
    repository: Repository,
    github: Any,
    cfg: Any,
    pr_data: dict,
    settings: Any,
) -> ReviewPlan:
    head_sha = str((pr_data.get("head") or {}).get("sha") or pull_request.head_sha)
    prev = last_reviewed(session, pull_request.id)

    # nothing new: this exact head was already reviewed by the AI
    if prev is not None and prev.reviewed_sha == head_sha:
        plan.saved_usd_estimate = avg_review_cost(session, pull_request.id)
        return _skip(plan, "unchanged", f"head {_short(head_sha)} already reviewed")

    # per-PR limits (static analysis and the global caps are separate)
    per_hour, per_pr_usd = _limits(settings, cfg)
    if per_hour > 0 or per_pr_usd > 0:
        recent, spent = pr_ai_usage(session, pull_request.id, exclude_job=job.id)
        if per_hour > 0 and recent >= per_hour:
            plan.saved_usd_estimate = avg_review_cost(session, pull_request.id)
            return _skip(
                plan,
                "limit_hourly",
                f"{recent} AI reviews of this PR in the last hour (limit {per_hour})",
                f"this pull request had {recent} AI reviews in the last hour "
                f"(limit {per_hour} per hour). New pushes are not reviewed until the hour "
                "passes; the next review then covers every change since the last one.",
            )
        if per_pr_usd > 0 and spent >= per_pr_usd:
            plan.saved_usd_estimate = avg_review_cost(session, pull_request.id)
            return _skip(
                plan,
                "limit_budget",
                f"${spent:.4f} spent on this PR (limit ${per_pr_usd:.2f})",
                f"the AI budget for this pull request (${per_pr_usd:.2f}) is spent. "
                "New pushes are not reviewed by AI.",
            )

    incremental_on = settings.incremental_review and cfg.incremental is not False
    if prev is None:
        plan.reason = "first review"
        return plan
    if not incremental_on:
        plan.reason = "incremental review turned off"
        return plan
    if prev.base_ref and plan.base_ref and prev.base_ref != plan.base_ref:
        plan.reason = f"base branch changed ({prev.base_ref} -> {plan.base_ref})"
        return plan
    if not (_SHA_RE.match(prev.reviewed_sha) and _SHA_RE.match(head_sha)):
        plan.reason = "unusable commit id"
        return plan
    try:
        cmp = github.compare(repository.full_name, prev.reviewed_sha, head_sha)
    except Exception as exc:  # noqa: BLE001 - 404/422: the old commit is gone
        plan.reason = (
            f"last reviewed commit {_short(prev.reviewed_sha)} unreachable ({type(exc).__name__})"
        )
        return plan
    status = str(cmp.get("status") or "")
    if status != "ahead":
        plan.reason = (
            f"history rewritten since {_short(prev.reviewed_sha)} (force-push or rebase; "
            f"compare status {status or 'unknown'})"
        )
        return plan
    commits = cmp.get("commits") or []
    total_commits = int(cmp.get("total_commits") or len(commits))
    if total_commits > len(commits):
        plan.reason = "too many commits since the last review to inspect"
        return plan
    if any(len(c.get("parents") or []) > 1 for c in commits):
        plan.reason = "base branch merged into the PR branch since the last review"
        return plan
    cmp_files = list(cmp.get("files") or [])
    if len(cmp_files) >= COMPARE_MAX_FILES:
        plan.reason = "compare result truncated (300 files)"
        return plan
    inc_lines = sum(changed_lines(f.get("patch")) for f in cmp_files)
    if inc_lines > plan.full_lines:
        plan.reason = "incremental diff larger than the full diff"
        return plan

    narrowed, kept = narrow_files(plan.files_data, cmp_files)
    narrowed_lines = sum(changed_lines(f.get("patch")) for f in narrowed)
    plan.base_sha = prev.reviewed_sha
    plan.line_map = LineMap(cmp_files)
    plan.kept_ranges = kept
    if not narrowed:
        plan.saved_usd_estimate = avg_review_cost(session, pull_request.id)
        return _skip(
            plan,
            "nothing_new",
            f"no reviewable change inside the PR diff since {_short(prev.reviewed_sha)}",
        )
    if narrowed_lines >= plan.full_lines:
        plan.reason = "the push touched every hunk of the PR"
        plan.base_sha = ""
        plan.line_map = None
        plan.kept_ranges = set()
        return plan
    plan.mode = "incremental"
    plan.files_data = narrowed
    plan.reviewed_lines = narrowed_lines
    plan.reason = f"changes since {_short(prev.reviewed_sha)}"
    plan.note = (
        f"Incremental review: only the hunks changed since `{_short(prev.reviewed_sha)}` "
        f"({narrowed_lines} of {plan.full_lines} changed lines) were reviewed; the rest of "
        "the PR was reviewed on earlier commits."
    )
    plan.carried = _carried_open(session, plan, pull_request.id, head_sha)
    return plan


def _carried_open(
    session: Session, plan: ReviewPlan, pull_request_id: int, head_sha: str
) -> list[tuple[str, str, int, str]]:
    """Open earlier findings on code this incremental review did not re-read,
    at their new-head line, for the summary's "still open" list."""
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
        path = e.file_path
        if plan.line_map is not None and e.anchor_sha == plan.base_sha:
            path = plan.line_map.path(e.file_path) or e.file_path
        line = plan.map_earlier(e.file_path, e.anchor_sha, e.line_start)
        if line is None:
            continue  # the push removed that line: re-checked or gone
        if any(p == path and lo <= line <= hi for p, lo, hi in plan.kept_ranges):
            continue  # re-read by this review: the repeat logic decides
        out.append((e.external_key, path, line, e.title))
    return out


def remap_earlier(plan: ReviewPlan | None) -> Callable[[Any], Any] | None:
    """For verify.repeats: an EarlierFinding with its line moved to the new head."""
    if plan is None or plan.line_map is None:
        return None

    def _map(e: Any) -> Any:
        if e.anchor_sha != plan.base_sha:
            return e
        line = plan.map_earlier(e.file_path, e.anchor_sha, e.line_start)
        path = plan.line_map.path(e.file_path) if plan.line_map else None
        if line is None:
            return e
        return replace(e, line_start=line, file_path=path or e.file_path)

    return _map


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

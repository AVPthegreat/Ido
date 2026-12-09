"""The faculty view: what each student keeps getting wrong, and whether it improves.

Input is what Ido already stores: pull requests (author login), the findings
posted on them (category, the concept label from teaching mode) and their
acceptance outcomes (ido.outcomes: accepted, fixed, dismissed, rejected,
ignored, open). No model is called and no code is read.

Scope (the same rule as /stats/spend and /stats/acceptance, plus one more):
- only repositories the caller's key may see, and only those in teaching mode
  (the snapshot the last review left on the repository row);
- a key without the `resolve` scope (a VIEWER: how students are given access)
  sees only the pull requests its linked GitHub account authored (matched by
  numeric account id, never by login), never classmates', and only its own
  repositories and batch in the filter choices;
- optional filters: one installation, one repository, one batch.

Over time: `timeline` has one bucket per UTC week (Monday start) of the
window, empty weeks included, with the findings posted, how many of them were
a repeat (a concept the same student was already flagged for in an earlier
pull request) and the week's most flagged concepts. `top_repeats` ranks the
concepts by how many students repeat them, with those students' logins.

Cost: one GROUP BY query over the window (repository, author, PR, concept,
category, outcome, day); everything else is arithmetic on its rows.
"""

from __future__ import annotations

import csv
import io
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ido.api.v1.acceptance import OUTCOME_SQL
from ido.api.v1.auth import Principal
from ido.api.v1.spend import _visible_repos
from ido.db.models import (
    Finding,
    Installation,
    PullRequest,
    Repository,
    Review,
    ReviewStatus,
    utcnow_naive,
)
from ido.db.models_human import FindingState, Scope, User
from ido.db.models_outcomes import FindingOutcome
from ido.outcomes import OUTCOMES
from ido.teaching.glossary import glossary

MAX_DAYS = 365
CONCEPT_SQL = Finding.evidence[("teaching", "concept")].as_string()
_DECIDED = ("accepted", "fixed", "dismissed", "rejected", "ignored")
# a change in the acted-on rate of at least this much between the two halves
# of the window is called a trend; smaller moves are "steady"
TREND_DELTA = 0.15
MIN_DECIDED_PER_HALF = 2
MAX_REPEAT_LOGINS = 50  # logins listed per concept; the rest are counted
TOP_REPEATS = 10
TOP_CONCEPTS_PER_WEEK = 3


def _counts() -> dict[str, int]:
    return {k: 0 for k in ("posted", *OUTCOMES)}


@dataclass
class _Half:
    posted: int = 0
    acted: int = 0  # accepted + fixed
    decided: int = 0
    prs: set[int] = field(default_factory=set)

    def out(self) -> dict[str, Any]:
        return {
            "posted": self.posted,
            "pull_requests": len(self.prs),
            "findings_per_pr": round(self.posted / len(self.prs), 2) if self.prs else None,
            "decided": self.decided,
            "acted_rate": round(self.acted / self.decided, 3) if self.decided else None,
        }


@dataclass
class _Student:
    login: str
    repositories: set[str] = field(default_factory=set)
    batches: set[str] = field(default_factory=set)
    prs: set[int] = field(default_factory=set)
    counts: dict[str, int] = field(default_factory=_counts)
    concepts: dict[str, dict[str, Any]] = field(default_factory=dict)
    first: _Half = field(default_factory=_Half)
    second: _Half = field(default_factory=_Half)


def _trend(first: _Half, second: _Half) -> str | None:
    if first.decided < MIN_DECIDED_PER_HALF or second.decided < MIN_DECIDED_PER_HALF:
        return None
    delta = second.acted / second.decided - first.acted / first.decided
    if delta >= TREND_DELTA:
        return "improving"
    if delta <= -TREND_DELTA:
        return "slipping"
    return "steady"


def _batch_of(snapshot: dict[str, Any], author: str) -> str | None:
    batches = snapshot.get("batches") or {}
    label = batches.get(author.lower()) if isinstance(batches, dict) else None
    return label or snapshot.get("batch") or snapshot.get("topic_batch") or None


@dataclass
class _Repo:
    name: str
    snap: dict[str, Any]
    installation_id: int
    installation: str


def _teaching_repos(session: Session, principal: Principal) -> dict[int, _Repo]:
    """Every repository this key may see whose last review ran in teaching mode."""
    visible = _visible_repos(session, principal)
    if not visible:
        return {}
    q = (
        select(
            Repository.id,
            Repository.full_name,
            Repository.config,
            Repository.installation_id,
            Installation.account_login,
        )
        .join(Installation, Installation.id == Repository.installation_id)
        .where(Repository.id.in_(list(visible)))
    )
    out: dict[int, _Repo] = {}
    for rid, name, config, inst_id, account in session.execute(q).all():
        snap = (config or {}).get("teaching") if isinstance(config, dict) else None
        if isinstance(snap, dict) and snap.get("mode") == "teaching":
            out[int(rid)] = _Repo(str(name), snap, int(inst_id), str(account or ""))
    return out


def _labels(snap: dict[str, Any]) -> set[str]:
    raw = snap.get("batches")
    batches: dict[str, Any] = raw if isinstance(raw, dict) else {}
    return {str(x) for x in (*batches.values(), snap.get("batch"), snap.get("topic_batch")) if x}


def faculty_overview(
    session: Session,
    principal: Principal,
    *,
    days: int = 90,
    installation_id: int | None = None,
    repository: str | None = None,
    batch: str | None = None,
) -> dict[str, Any]:
    days = max(1, min(MAX_DAYS, days))
    now = utcnow_naive()
    window_start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
    midpoint = (window_start + (now - window_start) / 2).date().isoformat()
    self_only = Scope.resolve.value not in principal.scopes
    every = _teaching_repos(session, principal)
    own_id: int | None = None
    if self_only:
        # a student key: only pull requests whose author is this user's linked
        # GitHub account (by numeric id, never by login), and only the
        # repositories and batch labels of those pull requests
        user = session.get(User, principal.user_id)
        own_id = user.github_id if user is not None else None
        own_repos = (
            set(
                session.scalars(
                    select(PullRequest.repository_id)
                    .where(
                        PullRequest.author_github_id == own_id,
                        PullRequest.repository_id.in_(list(every)),
                    )
                    .distinct()
                )
            )
            if own_id is not None and every
            else set()
        )
        every = {rid: r for rid, r in every.items() if rid in own_repos}
    repos = {
        rid: r
        for rid, r in every.items()
        if (installation_id is None or r.installation_id == installation_id)
        and (not repository or r.name == repository)
    }
    g = glossary()
    students: dict[str, _Student] = {}
    # (day, pr id, student key, concept, findings): the input of the timeline
    events: list[tuple[str, int, str, str, int]] = []

    if repos:
        concept = CONCEPT_SQL.label("concept")
        outcome = OUTCOME_SQL.label("outcome")
        day = func.date(Review.created_at).label("day")
        q = (
            select(
                PullRequest.repository_id,
                PullRequest.author_login,
                PullRequest.id,
                concept,
                Finding.category,
                outcome,
                day,
                func.count(Finding.id),
            )
            .join(Review, Review.id == Finding.review_id)
            .join(PullRequest, PullRequest.id == Review.pull_request_id)
            .outerjoin(FindingState, FindingState.finding_id == Finding.id)
            .outerjoin(FindingOutcome, FindingOutcome.finding_id == Finding.id)
            .where(
                PullRequest.repository_id.in_(list(repos)),
                Review.status == ReviewStatus.posted.value,
                Finding.comment_id.is_not(None),
                Review.created_at >= window_start,
            )
            .group_by(
                PullRequest.repository_id,
                PullRequest.author_login,
                PullRequest.id,
                concept,
                Finding.category,
                outcome,
                day,
            )
        )
        if self_only:
            q = q.where(PullRequest.author_github_id == own_id)
        for repo_id, author, pr_id, cid, category, out, day_v, n in session.execute(q).all():
            author = str(author or "").strip() or "(unknown)"
            name, snap = repos[int(repo_id)].name, repos[int(repo_id)].snap
            label = _batch_of(snap, author)
            if batch and label != batch:
                continue
            key = author.lower()
            st = students.setdefault(key, _Student(login=author))
            st.repositories.add(name)
            if label:
                st.batches.add(label)
            st.prs.add(int(pr_id))
            n = int(n)
            out = str(out)
            st.counts["posted"] += n
            st.counts[out] += n
            cid = cid if g.get(cid) else g.category_fallback.get(category, "readability")
            c = st.concepts.setdefault(cid, {"posted": 0, "prs": set(), **_counts()})
            c["posted"] += n
            c[out] += n
            c["prs"].add(int(pr_id))
            events.append((str(day_v)[:10], int(pr_id), key, cid, n))
            half = st.first if str(day_v)[:10] < midpoint else st.second
            half.posted += n
            half.prs.add(int(pr_id))
            if out in _DECIDED:
                half.decided += n
                if out in ("accepted", "fixed"):
                    half.acted += n

    concept_totals: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"posted": 0, "students": 0, "repeat_students": 0, "repeat_logins": []}
    )
    rows: list[dict[str, Any]] = []
    for st in students.values():
        concepts = []
        for cid, c in sorted(st.concepts.items(), key=lambda kv: (-kv[1]["posted"], kv[0])):
            info = g.get(cid)
            repeat = len(c["prs"]) >= 2
            concepts.append(
                {
                    "concept": cid,
                    "title": info.title if info else cid,
                    "posted": c["posted"],
                    "pull_requests": len(c["prs"]),
                    "repeat": repeat,
                    **{k: c[k] for k in OUTCOMES},
                }
            )
            tot = concept_totals[cid]
            tot["posted"] += c["posted"]
            tot["students"] += 1
            if repeat:
                tot["repeat_students"] += 1
                tot["repeat_logins"].append(st.login)
        decided = sum(st.counts[k] for k in _DECIDED)
        rows.append(
            {
                "login": st.login,
                "repositories": sorted(st.repositories),
                "batches": sorted(st.batches),
                "pull_requests": len(st.prs),
                **st.counts,
                "decided": decided,
                "acted_rate": round((st.counts["accepted"] + st.counts["fixed"]) / decided, 3)
                if decided
                else None,
                "concepts": concepts,
                "repeat_concepts": [c["concept"] for c in concepts if c["repeat"]],
                "first_half": st.first.out(),
                "second_half": st.second.out(),
                "trend": _trend(st.first, st.second),
            }
        )
    rows.sort(key=lambda r: (-len(r["repeat_concepts"]), -r["posted"], r["login"].lower()))
    concept_rows = sorted(
        (
            {"concept": cid, "title": (g.get(cid).title if g.get(cid) else cid), **v}  # type: ignore[union-attr]
            for cid, v in concept_totals.items()
        ),
        key=lambda r: (-r["posted"], r["concept"]),
    )
    for r in concept_rows:
        logins = sorted(r["repeat_logins"], key=str.lower)
        # a large class: the first MAX_REPEAT_LOGINS names and a count of the rest
        r["repeat_logins"] = logins[:MAX_REPEAT_LOGINS]
        r["repeat_logins_more"] = len(logins) - len(r["repeat_logins"])
    top_repeats = sorted(
        (r for r in concept_rows if r["repeat_students"]),
        key=lambda r: (-r["repeat_students"], -r["posted"], r["concept"]),
    )[:TOP_REPEATS]
    return {
        "scope": "self"
        if self_only
        else ("repositories" if principal.allowed_repositories is not None else "all"),
        "days": days,
        "window_start_utc": window_start.date().isoformat(),
        "midpoint_utc": midpoint,
        "generated_at_utc": now.replace(microsecond=0).isoformat() + "Z",
        "repositories": [
            {
                "id": rid,
                "full_name": r.name,
                "installation_id": r.installation_id,
                "level": r.snap.get("level") or "intermediate",
                "batch": r.snap.get("batch") or r.snap.get("topic_batch"),
            }
            for rid, r in sorted(repos.items(), key=lambda kv: kv[1].name)
        ],
        # filter choices: everything this key may see in teaching mode, unfiltered
        "options": {
            "installations": [
                {"id": i, "account": a}
                for i, a in sorted({(r.installation_id, r.installation) for r in every.values()})
            ],
            "repositories": sorted(r.name for r in every.values()),
            "batches": sorted(
                {b for r in every.values() if (b := _batch_of(r.snap, principal.login))}
                if self_only
                else set().union(*(_labels(r.snap) for r in every.values()))
            ),
        },
        "students": rows,
        "concepts": concept_rows,
        "top_repeats": [
            {
                "concept": r["concept"],
                "title": r["title"],
                "repeat_students": r["repeat_students"],
                "students": r["students"],
                "posted": r["posted"],
                "logins": r["repeat_logins"],  # already capped
                "more_logins": r["repeat_logins_more"],
            }
            for r in top_repeats
        ],
        "timeline": _timeline(events, window_start.date(), now.date(), g),
    }


def _week(d: date) -> date:
    return d - timedelta(days=d.weekday())


def _timeline(
    events: list[tuple[str, int, str, str, int]], start: date, end: date, g: Any
) -> list[dict[str, Any]]:
    """One bucket per UTC week (Monday start) from the window's first week to
    this week, empty weeks included so a chart shows the gaps.

    A finding is a repeat when the same student was flagged for the same
    concept in an earlier pull request (earlier day, or the same day and a
    lower pull request id), within the window."""
    weeks: dict[date, dict[str, Any]] = {}
    w = _week(start)
    while w <= end:
        weeks[w] = {"posted": 0, "repeats": 0, "prs": set(), "students": set(), "c": Counter()}
        w += timedelta(days=7)
    first_pr: dict[tuple[str, str], int] = {}
    for day_s, pr_id, student, cid, n in sorted(events, key=lambda e: (e[0], e[1])):
        try:
            d = date.fromisoformat(day_s)
        except ValueError:
            continue
        bucket = weeks.get(_week(d))
        if bucket is None:  # outside the window (cannot happen with the query's filter)
            continue
        seen = first_pr.setdefault((student, cid), pr_id)
        bucket["posted"] += n
        bucket["repeats"] += n if seen != pr_id else 0
        bucket["prs"].add(pr_id)
        bucket["students"].add(student)
        bucket["c"][cid] += n
    out = []
    for w, b in weeks.items():
        top = sorted(b["c"].items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_CONCEPTS_PER_WEEK]
        out.append(
            {
                "week_start_utc": w.isoformat(),
                "posted": b["posted"],
                "repeats": b["repeats"],
                "pull_requests": len(b["prs"]),
                "students": len(b["students"]),
                "top_concepts": [
                    {"concept": cid, "title": (c.title if (c := g.get(cid)) else cid), "posted": n}
                    for cid, n in top
                ],
            }
        )
    return out


CSV_COLUMNS = [
    "student",
    "batches",
    "repositories",
    "concept",
    "concept_title",
    "posted",
    "pull_requests",
    "repeat",
    "accepted",
    "fixed",
    "dismissed",
    "rejected",
    "ignored",
    "open",
    "student_acted_rate",
    "student_trend",
]


def _cell(value: Any) -> str:
    """Spreadsheet-safe: a cell starting with = + - @ (or a tab/CR) is a
    formula in Excel and Sheets; batch labels and logins come from repositories."""
    text = "" if value is None else str(value)
    if text and text[0] in "=+-@\t\r":
        return "'" + text
    return text


def overview_csv(data: dict[str, Any]) -> str:
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(CSV_COLUMNS)
    for st in data["students"]:
        for c in st["concepts"] or [{}]:
            w.writerow(
                [
                    _cell(v)
                    for v in (
                        st["login"],
                        ";".join(st["batches"]),
                        ";".join(st["repositories"]),
                        c.get("concept", ""),
                        c.get("title", ""),
                        c.get("posted", 0),
                        c.get("pull_requests", 0),
                        "yes" if c.get("repeat") else "no",
                        c.get("accepted", 0),
                        c.get("fixed", 0),
                        c.get("dismissed", 0),
                        c.get("rejected", 0),
                        c.get("ignored", 0),
                        c.get("open", 0),
                        "" if st["acted_rate"] is None else st["acted_rate"],
                        st["trend"] or "",
                    )
                ]
            )
    return buf.getvalue()

"""Offline teaching-mode showcase: student pull requests in, tutor comments and
the faculty view out. No network, no API key, no paid model call.

    ido teaching-demo [--dir examples/teaching-demo] [--json]

The sample (examples/teaching-demo/) is a `.ido.yml` plus one JSON file per
student pull request: author, number, title, how many days ago it was opened,
the diff and the model's canned answer. Some canned answers deliberately
contain the corrected code (a fenced block, a one-click ```suggestion, an
inline call): a model can ignore the "hint, not the fix" instruction, and the
showcase proves the checker removes it before a student sees it.

What is real: diff parsing, the evidence gate, the teaching prompt switch, the
no-full-fix checker, the comment layout, storage, the concept labels and the
faculty aggregation (the same `faculty_overview` the dashboard API serves).
What is canned: the model's answers, the GitHub client (a fake that records
the posted review), the dates (each review is back-dated by `days_ago` so
the weekly timeline has something to show) and what the student did next
(`later`: an outcome per finding, stored the way Ido's acceptance tracking
stores a later push that fixed it, so "acted on" has data).

Runs on a throwaway sqlite database in a temp directory, never on the
configured one: the environment is pinned before settings are read, and the
working directory is the temp directory so no `.env` is picked up.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

DEFAULT_DIR = Path(__file__).resolve().parents[3] / "examples" / "teaching-demo"

# pinned for the run, restored afterwards; IDO_LLM_API_KEY empty = no paid model
_ENV = {
    "IDO_APP_ENV": "test",
    "IDO_REDIS_URL": "redis://127.0.0.1:1/0",  # never used: nothing is queued
    "IDO_GITHUB_WEBHOOK_SECRET": "teaching-demo",
    "IDO_LLM_MODEL": "canned-teaching-demo",
    "IDO_LLM_API_KEY": "",
    "IDO_PIPELINE": "single",
    "IDO_STATIC_ONLY": "false",
    "IDO_DASHBOARD_PUBLIC_URL": "https://ido.example.edu",
}


@dataclass
class SamplePR:
    number: int
    title: str
    login: str
    github_id: int
    days_ago: int
    diff: str
    answer: dict[str, Any]
    leaked: list[str] = field(default_factory=list)  # fix text the model wrote
    # simulated: what the student did after the review, one per canned finding
    # ("fixed", "ignored", ...; "" or missing = still open)
    later: list[str] = field(default_factory=list)


@dataclass
class ShowcaseResult:
    comments: list[dict[str, Any]]  # {pr, author, path, line, body}
    summaries: list[dict[str, Any]]  # {pr, author, body}
    overview: dict[str, Any]
    leaks: list[str]  # fix text from the canned answers found in a student comment


def _fix_texts(answer: dict[str, Any]) -> list[str]:
    """The code lines the canned model wrote in a fenced block or as a long
    inline span: none of them may reach a student."""
    out: list[str] = []
    for f in answer.get("findings") or []:
        for key in ("description", "suggested_fix"):
            text = str(f.get(key) or "")
            inside = False
            for line in text.splitlines():
                if line.lstrip().startswith("```"):
                    inside = not inside
                    continue
                if inside and line.strip():
                    out.append(line.strip())
            for i, part in enumerate(text.split("`")):
                if i % 2 == 1 and len(part) > 20 and "(" in part:
                    out.append(part)
    return out


def load_sample(directory: Path) -> tuple[str, list[SamplePR]]:
    cfg = (directory / ".ido.yml").read_text(encoding="utf-8")
    prs: list[SamplePR] = []
    for path in sorted((directory / "prs").glob("*.json")):
        raw = json.loads(path.read_text(encoding="utf-8"))
        prs.append(
            SamplePR(
                number=int(raw["number"]),
                title=str(raw["title"]),
                login=str(raw["author"]["login"]),
                github_id=int(raw["author"]["id"]),
                days_ago=int(raw.get("days_ago", 0)),
                diff=str(raw["diff"]),
                answer=dict(raw["model_answer"]),
                leaked=_fix_texts(raw["model_answer"]),
                later=[str(x or "") for x in raw.get("later") or []],
            )
        )
    if not prs:
        raise ValueError(f"no pull requests in {directory / 'prs'}")
    return cfg, prs


@contextmanager
def _offline_env(tmp: Path) -> Iterator[None]:
    from ido.core.config import get_settings
    from ido.db import session as db_session

    saved = {k: os.environ.get(k) for k in (*_ENV, "IDO_DATABASE_URL")}
    cwd = Path.cwd()
    os.environ.update(_ENV)
    os.environ["IDO_DATABASE_URL"] = f"sqlite:///{tmp / 'teaching-demo.db'}"
    os.chdir(tmp)
    get_settings.cache_clear()
    db_session._engine = None
    db_session._session_factory = None
    try:
        yield
    finally:
        os.chdir(cwd)
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        get_settings.cache_clear()
        if db_session._engine is not None:
            db_session._engine.dispose()
        db_session._engine = None
        db_session._session_factory = None


def run_showcase(directory: Path = DEFAULT_DIR) -> ShowcaseResult:
    cfg_text, prs = load_sample(directory)
    with tempfile.TemporaryDirectory(prefix="ido-teaching-demo-") as tmp, _offline_env(Path(tmp)):
        return _run(cfg_text, prs)


def _run(cfg_text: str, prs: list[SamplePR]) -> ShowcaseResult:
    from sqlalchemy import update
    from sqlalchemy.orm import sessionmaker

    import ido.db.models  # noqa: F401 - register every table
    from ido.api.v1.auth import Principal
    from ido.db.base import Base
    from ido.db.models import (
        Finding,
        Installation,
        PullRequest,
        Repository,
        Review,
        ReviewJob,
        utcnow_naive,
    )
    from ido.db.models_human import Scope
    from ido.db.models_outcomes import FindingOutcome
    from ido.db.session import get_engine
    from ido.github.fake import FakeGitHubClient
    from ido.llm.client import FakeLLM
    from ido.outcomes import OUTCOMES
    from ido.repo_config import parse_repo_config
    from ido.review.local import split_diff
    from ido.review.pipeline import run_pipeline
    from ido.teaching.faculty import faculty_overview

    engine = get_engine()
    Base.metadata.create_all(engine)
    s = sessionmaker(bind=engine, expire_on_commit=False)()
    try:
        inst = Installation(installation_id=1, account_login="demo-college")
        s.add(inst)
        s.flush()
        repo = Repository(
            github_repo_id=1, installation_id=inst.id, full_name="demo-college/cs101-assignments"
        )
        s.add(repo)
        s.commit()
        comments: list[dict[str, Any]] = []
        summaries: list[dict[str, Any]] = []
        leaks: list[str] = []
        for i, sp in enumerate(prs):
            head = f"{i + 1:040x}"
            pull = {
                "number": sp.number,
                "title": sp.title,
                "body": "",
                "state": "open",
                "user": {"login": sp.login, "id": sp.github_id},
                "head": {
                    "sha": head,
                    "ref": f"pr-{sp.number}",
                    "repo": {"full_name": repo.full_name},
                },
                "base": {"sha": "0" * 40, "ref": "main", "repo": {"full_name": repo.full_name}},
            }
            pr = PullRequest(
                repository_id=repo.id,
                number=sp.number,
                head_sha=head,
                title=sp.title,
                author_login=sp.login,
                author_github_id=sp.github_id,
            )
            s.add(pr)
            s.flush()
            job = ReviewJob(pull_request_id=pr.id, trigger="webhook", commit_sha=head)
            s.add(job)
            s.commit()
            gh = FakeGitHubClient(pull=pull, files=split_diff(sp.diff))
            run_pipeline(
                s,
                job=job,
                pull_request=pr,
                repository=repo,
                llm=FakeLLM([sp.answer]),
                github=gh,
                repo_config=parse_repo_config(cfg_text),
            )
            when = utcnow_naive() - timedelta(days=sp.days_ago)
            review_ids = [r.id for r in s.query(Review).filter(Review.pull_request_id == pr.id)]
            s.execute(update(Review).where(Review.id.in_(review_ids)).values(created_at=when))
            s.execute(
                update(Finding).where(Finding.review_id.in_(review_ids)).values(created_at=when)
            )
            posted = {
                (f.file_path, f.line_start): f
                for f in s.query(Finding).filter(
                    Finding.review_id.in_(review_ids), Finding.comment_id.is_not(None)
                )
            }
            for draft, outcome in zip(sp.answer.get("findings") or [], sp.later, strict=False):
                row = posted.get((draft.get("file_path"), draft.get("line_start")))
                if row is not None and outcome in OUTCOMES and outcome != "open":
                    s.add(FindingOutcome(finding_id=row.id, outcome=outcome, reason="demo"))
            s.commit()
            for call in gh.calls:
                if call["op"] != "post_review":
                    continue
                summaries.append({"pr": sp.number, "author": sp.login, "body": call["body"]})
                for c in call["comments"]:
                    comments.append(
                        {
                            "pr": sp.number,
                            "author": sp.login,
                            "path": c.get("path"),
                            "line": c.get("line"),
                            "body": c["body"],
                        }
                    )
                    leaks += [t for t in sp.leaked if t in c["body"]]
        faculty = Principal(
            user_id=0,
            login="demo-instructor",
            role="REVIEWER",
            scopes=frozenset({Scope.read.value, Scope.resolve.value}),
            allowed_repositories=frozenset({repo.full_name}),
            key_prefix="demo",
        )
        overview = faculty_overview(s, faculty, days=30)
        return ShowcaseResult(comments, summaries, overview, leaks)
    finally:
        s.close()


def _pct(v: float | None) -> str:
    return "n/a" if v is None else f"{round(v * 100)}%"


def render(result: ShowcaseResult) -> str:
    """The student-facing comments, then the faculty summary, as plain text."""
    out: list[str] = [
        "IDO TEACHING MODE - OFFLINE SHOWCASE",
        "Model answers are canned (no network, no API key); the pipeline, the evidence gate,",
        "the no-full-fix checker, storage and the faculty aggregation are the real code.",
        "Dates and what each student did after a review (fixed / ignored) are simulated.",
        "",
        "=" * 78,
        "WHAT THE STUDENT SEES (inline comments on their pull requests)",
        "=" * 78,
    ]
    for c in result.comments:
        out += ["", f"--- PR #{c['pr']} by {c['author']} - {c['path']}:{c['line']} ---", c["body"]]
    if result.summaries:
        s0 = result.summaries[0]
        out += ["", f"--- review summary on PR #{s0['pr']} ---", s0["body"]]
    o = result.overview
    out += [
        "",
        "=" * 78,
        f"WHAT FACULTY SEE (Class insights, last {o['days']} days, scope: {o['scope']})",
        "=" * 78,
        "",
        "Top repeated mistakes (same concept in two or more of a student's pull requests):",
    ]
    if not o["top_repeats"]:
        out.append("  none yet")
    for r in o["top_repeats"]:
        out.append(
            f"  {r['title']}: repeated by {r['repeat_students']} of {r['students']} students "
            f"({', '.join(r['logins'])}"
            + (f" +{r['more_logins']} more" if r.get("more_logins") else "")
            + f"), {r['posted']} findings"
        )
    out += ["", "Per student:"]
    for st in o["students"]:
        repeats = ", ".join(st["repeat_concepts"]) or "none"
        out.append(
            f"  {st['login']}: {st['pull_requests']} PRs, {st['posted']} findings, "
            f"acted on {_pct(st['acted_rate'])}, repeats: {repeats}"
        )
        for c in st["concepts"]:
            out.append(
                f"      {c['title']:<28} {c['posted']} in {c['pull_requests']} PR(s)"
                + ("  REPEAT" if c["repeat"] else "")
            )
    out += ["", "Per concept (whole class):"]
    for c in o["concepts"]:
        out.append(
            f"  {c['title']:<28} {c['posted']} findings, {c['students']} students, "
            f"{c['repeat_students']} repeated"
        )
    out += ["", "Over time (UTC weeks with activity; findings / of which repeats):"]
    for w in o["timeline"]:
        if w["posted"]:
            top = ", ".join(t["title"] for t in w["top_concepts"])
            out.append(f"  week of {w['week_start_utc']}: {w['posted']} / {w['repeats']}  ({top})")
    out += [
        "",
        "Check: corrected code written by the canned model reached a student: "
        + ("YES - " + "; ".join(result.leaks) if result.leaks else "no (all removed)"),
    ]
    return "\n".join(out)


def main(directory: str | None = None, *, as_json: bool = False) -> int:
    result = run_showcase(Path(directory) if directory else DEFAULT_DIR)
    if as_json:
        print(
            json.dumps(
                {
                    "comments": result.comments,
                    "summaries": result.summaries,
                    "overview": result.overview,
                    "leaks": result.leaks,
                },
                indent=2,
            )
        )
    else:
        print(render(result))
    return 1 if result.leaks else 0

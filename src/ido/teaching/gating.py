"""`/ido fix` in teaching mode: the full fix is the instructor's call.

Outside teaching mode `/ido fix` already needs write access to the repository.
In a course that is not enough: students usually have write access to their
own assignment repositories, so in teaching mode a writer may request a fix
only when they are an instructor:

- the logins listed in `instructors` (organisation file first), or, when no
  list is set, any writer who is not the author of the pull request;
- anyone else with write access (the PR author included) only once the finding
  is older than `reveal_fix_after` hours; with `never` (the default), never.

Settings come from GitHub (organisation `.github/.ido.yml`, then the
repository's `.ido.yml`); when GitHub cannot be read, from the repository's
last known teaching settings, so an outage never unlocks a fix.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from ido.teaching.config import TeachingConfig, resolve_teaching, snapshot_of


@dataclass
class FixDecision:
    allowed: bool
    reason: str  # instructor | revealed | not_teaching | locked | locked_never
    message: str = ""


def teaching_for(github: Any, repository: Any) -> TeachingConfig | None:
    from ido.repo_config import load_repo_config_github

    cfg = load_repo_config_github(github, repository.full_name)
    resolve_teaching(github, repository.full_name, cfg, snapshot_of(repository))
    return cfg.teaching


def _aware(at: datetime | None) -> datetime | None:
    if at is None:
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


def decide_fix(
    t: TeachingConfig | None,
    *,
    commenter: str,
    pr_author: str,
    finding_created_at: datetime | None,
    now: datetime | None = None,
) -> FixDecision:
    if t is None:
        return FixDecision(True, "not_teaching")
    who = (commenter or "").lower()
    author = (pr_author or "").lower()
    if t.instructors:
        if who in t.instructors:
            return FixDecision(True, "instructor")
    elif who and who != author:
        return FixDecision(True, "instructor")
    if t.reveal_fix_after_hours is None:
        return FixDecision(
            False,
            "locked_never",
            "This repository is in teaching mode: Ido explains the problem and gives a hint, "
            "and only an instructor can ask for the full fix. Try the hint first; ask your "
            "instructor if you are stuck. Nothing was changed.",
        )
    now = now or datetime.now(UTC)
    created = _aware(finding_created_at)
    hours = t.reveal_fix_after_hours
    if created is not None and (now - created).total_seconds() >= hours * 3600:
        return FixDecision(True, "revealed")
    left = hours if created is None else max(0.0, hours - (now - created).total_seconds() / 3600)
    return FixDecision(
        False,
        "locked",
        "This repository is in teaching mode: Ido gives a hint first. The full fix can be "
        f"requested {hours:g} hours after the comment (about {left:.0f} hours from now), or "
        "by an instructor at any time. Nothing was changed.",
    )

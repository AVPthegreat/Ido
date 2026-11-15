"""`/ido fix` in teaching mode: the full fix is the instructor's call.

Outside teaching mode `/ido fix` already needs write access to the repository.
In a course that is not enough: students usually have write access to their
own assignment repositories (and a shared class repository has many writers),
so in teaching mode:

- an instructor may ask at any time. Instructors are the `instructors` listed
  in the settings, matched by GitHub numeric account id, never by login alone:
  a numeric entry is used as is; a login is resolved to its id once and pinned
  on the repository row, so a renamed login re-registered by someone else does
  not become an instructor. The commenter's id comes from the webhook;
- everyone else with write access (the PR author included) only once the
  finding is older than `reveal_fix_after` hours; with `never` (the default),
  never. With no `instructors` list nobody gets a fix early.

Settings come from GitHub (organisation `.github/.ido.yml`, then the
repository's `.ido.yml`); when GitHub cannot be read, from the repository's
last known teaching settings, so an outage never unlocks a fix.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from threading import Lock
from typing import Any

from ido.teaching.config import (
    TeachingConfig,
    org_repo_installed,
    resolve_teaching,
    snapshot_of,
)


@dataclass
class FixDecision:
    allowed: bool
    reason: str  # instructor | revealed | not_teaching | locked | locked_never
    message: str = ""


def lookup_id(login: str) -> int:
    from ido.api.v1.github_link import lookup_github_account_id

    return lookup_github_account_id(login, timeout=5.0)


def teaching_for(session: Any, github: Any, repository: Any) -> TeachingConfig | None:
    from ido.repo_config import load_repo_config_github

    cfg = load_repo_config_github(github, repository.full_name)
    resolve_teaching(
        github,
        repository.full_name,
        cfg,
        snapshot_of(repository),
        org_access=org_repo_installed(session, repository),
    )
    return cfg.teaching


# login -> account id pins, per installation, shared by every repository of a
# class in this process (the pins are also kept on each repository row)
_installation_pins: dict[tuple[int, str], int] = {}
_pins_lock = Lock()


def clear_installation_pins() -> None:
    with _pins_lock:
        _installation_pins.clear()


def instructor_ids(
    repository: Any, t: TeachingConfig, resolve: Callable[[str], int] | None = None
) -> set[int]:
    """Numeric ids of the configured instructors; logins resolved once and pinned
    on the repository row (`teaching.instructor_pins`). A login that cannot be
    resolved counts as nobody."""
    resolve = resolve or lookup_id
    ids = set(t.instructor_ids)
    config = dict(repository.config or {})
    snap = dict(config.get("teaching") or {}) if isinstance(config.get("teaching"), dict) else {}
    pins = dict(snap.get("instructor_pins") or {})
    changed = False
    inst = int(getattr(repository, "installation_id", 0) or 0)
    for login in t.instructors:
        pinned = pins.get(login)
        if isinstance(pinned, int):
            ids.add(pinned)
            with _pins_lock:
                _installation_pins.setdefault((inst, login), pinned)
            continue
        with _pins_lock:
            cached = _installation_pins.get((inst, login))
        if cached is None:
            try:
                cached = int(resolve(login))
            except Exception:  # noqa: BLE001 - unresolvable: not an instructor
                continue
            with _pins_lock:
                cached = _installation_pins.setdefault((inst, login), cached)
        uid = cached
        pins[login] = uid
        ids.add(uid)
        changed = True
    if changed:
        snap["instructor_pins"] = pins
        if "mode" not in snap:
            snap["mode"] = "teaching"
        config["teaching"] = snap
        repository.config = config
    return ids


def _aware(at: datetime | None) -> datetime | None:
    if at is None:
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=UTC)


def decide_fix(
    t: TeachingConfig | None,
    *,
    commenter_id: int | None,
    instructors: set[int],
    finding_created_at: datetime | None,
    now: datetime | None = None,
) -> FixDecision:
    if t is None:
        return FixDecision(True, "not_teaching")
    if commenter_id is not None and commenter_id in instructors:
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

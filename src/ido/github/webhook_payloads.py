"""Shape of the webhook payloads Ido ingests, checked BEFORE ingestion.

A signed delivery whose shape is wrong (no `installation`, a `pull_request`
without a number, an id that is a string) can never succeed on a retry, so the
webhook answers 400 at once instead of a 500 that GitHub shows as an outage.
Real errors inside ingestion are NOT caught as "malformed" any more: they stay
500 with the traceback logged (review of PR #47; the handler used to catch
KeyError/TypeError/AttributeError around the whole ingest and hide bugs as 400).

Only the fields Ido reads are declared; everything else is allowed and ignored.
Fields GitHub sends as null in real life stay optional: a PR opened by a
deleted account has `"user": null` (shown as "ghost" on GitHub).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict, StrictBool, StrictInt, StrictStr, ValidationError

GHOST_LOGIN = "ghost"  # GitHub's name for a deleted account


class _Loose(BaseModel):
    model_config = ConfigDict(extra="allow")


class _Account(_Loose):
    login: StrictStr | None = None
    id: StrictInt | None = None
    type: StrictStr | None = None


class _Installation(_Loose):
    id: StrictInt
    account: _Account | None = None


class _Repository(_Loose):
    id: StrictInt
    full_name: StrictStr
    default_branch: StrictStr | None = None


class _Ref(_Loose):
    sha: StrictStr | None = None
    ref: StrictStr | None = None


class _PullRequest(_Loose):
    number: StrictInt
    head: _Ref
    base: _Ref | None = None
    user: _Account | None = None
    draft: StrictBool | None = None
    state: StrictStr | None = None
    title: StrictStr | None = None


class PullRequestEvent(_Loose):
    action: StrictStr
    installation: _Installation
    repository: _Repository
    pull_request: _PullRequest


def pull_request_shape_error(payload: dict) -> str | None:
    """None when `payload` has the pull_request event shape Ido needs, else a short
    reason (field paths only, never values: the payload is attacker-controlled)."""
    try:
        PullRequestEvent.model_validate(payload)
    except ValidationError as exc:
        where = sorted({".".join(str(p) for p in e["loc"]) for e in exc.errors()})
        return "malformed pull_request payload: " + ", ".join(where[:5])
    return None

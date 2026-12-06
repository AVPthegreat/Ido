"""How far Ido may trust a production error before it lets a fix auto-merge.

The error's frames, release and message come from the webhook payload. For
a server-side SDK that payload is signed with the repository's own key, but
a Sentry browser / mobile DSN is PUBLIC: anyone can send an event with any
frames through it, and Sentry forwards it signed with the real integration
secret. So, besides the signature, three facts are checked and recorded
(the trusted_origin, release_verified and frames_verified merge gates in
ido.prodfix.policy):

  origin   the error came through the GENERIC webhook, signed in the Ido
           scheme (X-Ido-Signature) with the per-repository key, AND names
           a known server-side platform (ido.prodfix.events.classify_origin).
           An error delivered through the Sentry integration never passes:
           its platform / sdk.name are written by whoever sent the event,
           and a browser DSN is public. Opt-in exception, OFF by default:
           IDO_PRODFIX_SENTRY_SERVER_PROJECTS lists "<key id>:<sentry
           project id>" pairs an operator has checked are server-only
           projects (no browser / mobile DSN); a Sentry event from such a
           project, via that key, that also classifies as server-side passes
  release  the release commit exists in the repository and is an ancestor
           of (or equal to) the default branch head (GitHub compare,
           base=release, head=default head: "ahead" or "identical", with
           merge base == release). An error that names a release Ido cannot
           find on the default branch is refused outright (no PR): it is
           forged, or from a branch Ido does not fix.
  frames   every application frame Ido examined is a file:line that exists
           at that release (ido.prodfix.locate.map_frames reports the rest)
  fresh    the release is at most IDO_PRODFIX_RELEASE_MAX_BEHIND commits
           behind the head (GitHub compare ahead_by), and every mapped
           frame file is identical at the release and at the head: an old
           ancestor release can name frames in code that has since changed

None of these lets a fix through on its own: each failing one only means
"PR only, a human decides".
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from typing import Any

from ido.github.client import GitHubError

_HEX = re.compile(r"[0-9a-f]{7,40}")


@dataclass(frozen=True)
class TrustCheck:
    ok: bool
    detail: str
    sha: str = ""  # release: the full sha the frames are read at
    behind: int = -1  # release: commits the default branch head is ahead (-1 unknown)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def parse_sentry_server_projects(raw: str) -> frozenset[tuple[str, str]]:
    """IDO_PRODFIX_SENTRY_SERVER_PROJECTS: "pfk_a:123,pfk_a:456" -> pairs.
    Malformed entries are ignored (they lift nothing)."""
    pairs: set[tuple[str, str]] = set()
    for item in (raw or "").split(","):
        key_id, sep, project = item.strip().partition(":")
        key_id, project = key_id.strip(), project.strip()
        if sep and key_id.startswith("pfk_") and project.isdigit():
            pairs.add((key_id, project))
    return frozenset(pairs)


def origin_check(
    origin: dict[str, Any] | None,
    sentry_server_projects: frozenset[tuple[str, str]] = frozenset(),
) -> TrustCheck:
    """May an error from this origin ever auto-merge? (module doc, "origin")"""
    o = origin or {}
    if not o.get("authenticated"):
        return TrustCheck(
            False, "the error was not delivered through the signed per-repository endpoint"
        )
    source = str(o.get("source") or "")
    scheme = str(o.get("scheme") or "")
    if source == "sentry" or scheme == "sentry":
        pair = (str(o.get("key_id") or ""), str(o.get("sentry_project") or ""))
        if not (pair[0] and pair[1] and pair in sentry_server_projects):
            return TrustCheck(
                False,
                "delivered through the Sentry integration: platform and SDK are written by "
                "the event's sender (a browser DSN is public), so the fix is a PR only",
            )
    elif source != "generic" or scheme != "ido":
        return TrustCheck(
            False,
            f"not the generic webhook signed with the per-repository key "
            f"(source {source[:20] or 'none'}, scheme {scheme[:20] or 'none'})",
        )
    if not o.get("server_side"):
        platform = str(o.get("platform") or "none")[:40]
        sdk = str(o.get("sdk") or "none")[:100]
        return TrustCheck(
            False,
            f"client-side or unknown source (platform {platform}, sdk {sdk}): "
            "anyone can send such events, so the fix is a PR only",
        )
    if source == "sentry" or scheme == "sentry":
        return TrustCheck(
            True,
            f"Sentry project {o.get('sentry_project')} is allowlisted as server-only "
            f"for key {o.get('key_id')} ({o.get('platform')})",
        )
    return TrustCheck(
        True, f"generic webhook signed with the per-repository key ({o.get('platform')})"
    )


def release_check(github: Any, repo: str, release_sha: str, head_sha: str) -> TrustCheck:
    """Is `release_sha` a commit on the default branch (head `head_sha`)?"""
    release = (release_sha or "").strip().lower()
    if not release:
        return TrustCheck(False, "the error names no release commit")
    if not _HEX.fullmatch(release):
        return TrustCheck(False, "the release is not a commit sha")
    if head_sha.lower().startswith(release):
        return TrustCheck(True, "the release is the default branch head", head_sha, 0)
    try:
        cmp = github.compare_commits(repo, release, head_sha) or {}
    except GitHubError as exc:
        return TrustCheck(
            False, f"release {release[:12]} not found in the repository ({exc.status})"
        )
    except Exception as exc:  # noqa: BLE001 - unknown = not verified
        return TrustCheck(
            False, f"release {release[:12]} could not be checked ({type(exc).__name__})"
        )
    full = str((cmp.get("base_commit") or {}).get("sha") or "").lower()
    merge_base = str((cmp.get("merge_base_commit") or {}).get("sha") or "").lower()
    status = str(cmp.get("status") or "")
    if not full or not full.startswith(release) or len(full) != 40:
        return TrustCheck(False, f"release {release[:12]} not found in the repository")
    if status not in ("ahead", "identical") or merge_base != full:
        return TrustCheck(
            False, f"release {release[:12]} is not on the default branch (compare: {status[:20]})"
        )
    ahead_by = cmp.get("ahead_by")
    behind = ahead_by if isinstance(ahead_by, int) and not isinstance(ahead_by, bool) else -1
    if status == "identical":
        behind = 0
    return TrustCheck(True, f"release {full[:12]} is on the default branch", full, max(-1, behind))


def frames_check(unmapped: list[str]) -> TrustCheck:
    if unmapped:
        shown = ", ".join(u[:120] for u in unmapped[:5])
        return TrustCheck(False, f"frames not found at the release: {shown}")
    return TrustCheck(True, "every application frame is a file:line at the release")


def freshness_check(release: TrustCheck, max_behind: int, changed: list[str]) -> TrustCheck:
    """Is the verified release recent enough for its frames to describe the
    code at the head? At most `max_behind` commits behind, and `changed`
    (mapped frame files that differ between the release and the head, or
    could not be read at the head) empty."""
    if not release.ok or not release.sha:
        return TrustCheck(False, "no verified release to compare with the head")
    if release.behind < 0:
        return TrustCheck(False, "how far the release is behind the head is unknown")
    if release.behind > max_behind:
        return TrustCheck(
            False,
            f"the release is {release.behind} commits behind the default branch head "
            f"(limit {max_behind})",
        )
    if changed:
        shown = ", ".join(c[:120] for c in changed[:5])
        return TrustCheck(False, f"frame files changed since the release: {shown}")
    return TrustCheck(
        True,
        f"release is {release.behind} commits behind the head; every frame file is unchanged",
    )

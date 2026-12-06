"""How far Ido may trust a production error before it lets a fix auto-merge.

The error's frames, release and message come from the webhook payload. For
a server-side SDK that payload is signed with the repository's own key, but
a Sentry browser / mobile DSN is PUBLIC: anyone can send an event with any
frames through it, and Sentry forwards it signed with the real integration
secret. So, besides the signature, three facts are checked and recorded
(the trusted_origin, release_verified and frames_verified merge gates in
ido.prodfix.policy):

  origin   the delivery was authenticated by the per-repository key AND the
           event is from a known server-side SDK / platform
           (ido.prodfix.events.classify_origin)
  release  the release commit exists in the repository and is an ancestor
           of (or equal to) the default branch head (GitHub compare,
           base=release, head=default head: "ahead" or "identical", with
           merge base == release). An error that names a release Ido cannot
           find on the default branch is refused outright (no PR): it is
           forged, or from a branch Ido does not fix.
  frames   every application frame Ido examined is a file:line that exists
           at that release (ido.prodfix.locate.map_frames reports the rest)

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

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def origin_check(origin: dict[str, Any] | None) -> TrustCheck:
    o = origin or {}
    if not o.get("authenticated"):
        return TrustCheck(
            False, "the error was not delivered through the signed per-repository endpoint"
        )
    if not o.get("server_side"):
        platform = str(o.get("platform") or "none")[:40]
        sdk = str(o.get("sdk") or "none")[:100]
        return TrustCheck(
            False,
            f"client-side or unknown source (platform {platform}, sdk {sdk}): "
            "anyone can send such events, so the fix is a PR only",
        )
    return TrustCheck(True, f"signed delivery from a server-side SDK ({o.get('platform')})")


def release_check(github: Any, repo: str, release_sha: str, head_sha: str) -> TrustCheck:
    """Is `release_sha` a commit on the default branch (head `head_sha`)?"""
    release = (release_sha or "").strip().lower()
    if not release:
        return TrustCheck(False, "the error names no release commit")
    if not _HEX.fullmatch(release):
        return TrustCheck(False, "the release is not a commit sha")
    if head_sha.lower().startswith(release):
        return TrustCheck(True, "the release is the default branch head", head_sha)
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
    return TrustCheck(True, f"release {full[:12]} is on the default branch", full)


def frames_check(unmapped: list[str]) -> TrustCheck:
    if unmapped:
        shown = ", ".join(u[:120] for u in unmapped[:5])
        return TrustCheck(False, f"frames not found at the release: {shown}")
    return TrustCheck(True, "every application frame is a file:line at the release")

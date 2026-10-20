"""`/ido` command parsing from PR comments (plan Section 12).

Commands (first one per comment wins):
  /ido fix F-XXXXX      — request a preview patch for a finding
  /ido approve FX-XXXX  — approve a preview -> fix branch + PR
  /ido reject FX-XXXX   — reject a preview
  /ido review           — re-request a review

Anything else (including /ido with no args) is not a command. A comment is
untrusted input: we only ever extract a fixed-shape token, never act on the
rest of the text.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_COMMAND_RE = re.compile(
    r"(?:^|\s)/(?P<cmd>ido)\s+(?P<name>fix|approve|reject|review)(?:\s+(?P<target>[A-Z]{1,2}-[A-Z0-9]{5}))?"
    r"(?=\s|$)",
    re.IGNORECASE,
)


@dataclass
class IdoCommand:
    name: str  # fix | approve | reject | review (lowercase)
    target: str  # e.g. "F-3K7QD" / "FX-5678" / "" for review

    @property
    def target_kind(self) -> str:
        return self.target.split("-", 1)[0] if self.target else ""


def parse_command(body: str) -> IdoCommand | None:
    """First /ido command in the comment, or None. Case-insensitive."""
    if not body:
        return None
    m = _COMMAND_RE.search(body)
    if m is None:
        return None
    return IdoCommand(
        name=m.group("name").lower(),
        target=(m.group("target") or "").upper(),
    )

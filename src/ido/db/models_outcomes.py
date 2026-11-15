"""What happened to each posted finding (acceptance tracking).

One row per finding Ido posted inline on a pull request. The row holds what
Ido OBSERVED on GitHub, without any model call:

  - `open`    nothing observed yet (or the code is back after a fix)
  - `fixed`   a later push changed the flagged lines and the review of that
              push did not report the finding again
  - `ignored` the pull request was merged or closed while the finding was
              still open

The human decision (`finding_states`, from the resolution workflow) is kept
where it already lives and always wins: the effective outcome the API reports
is computed by `ido.outcomes.effective_outcome`. No row = `open` (findings
posted before this table existed, until the next push observes them).
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ido.db.base import Base

JSONVariant = sa.JSON().with_variant(JSONB(), "postgresql")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class ObservedOutcome(enum.StrEnum):
    open = "open"
    fixed = "fixed"
    ignored = "ignored"


class FindingOutcome(Base):
    __tablename__ = "finding_outcomes"

    finding_id: Mapped[int] = mapped_column(
        sa.ForeignKey("findings.id", ondelete="CASCADE"), primary_key=True
    )
    outcome: Mapped[str] = mapped_column(
        sa.Text, default=ObservedOutcome.open.value, server_default="open", index=True
    )
    # Normalised text of the flagged lines at the commit the finding was posted
    # on. None = not captured yet; "" = nothing to track (blank or trivial lines,
    # or the file could not be read at that commit): such a finding is never
    # marked fixed by Ido, only by a human.
    anchor_text: Mapped[str | None] = mapped_column(sa.Text, default=None)
    reason: Mapped[str] = mapped_column(sa.Text, default="", server_default="")
    detail: Mapped[dict] = mapped_column(JSONVariant, default=dict)
    observed_sha: Mapped[str] = mapped_column(sa.Text, default="", server_default="")
    updated_at: Mapped[datetime] = mapped_column(sa.DateTime, default=_now, onupdate=_now)

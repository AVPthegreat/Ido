"""The demo-day integration joins review_0001 (#47) and trust_0001 (#46)."""

from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory

ROOT = Path(__file__).resolve().parents[2]


def _script() -> ScriptDirectory:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    return ScriptDirectory.from_config(cfg)


def test_single_head_is_above_both_branches() -> None:
    script = _script()
    heads = script.get_heads()
    assert len(heads) == 1, heads
    below = {r.revision for r in script.iterate_revisions(heads[0], "base")}
    assert {"review_0001", "trust_0001", "demoday_0001", "proof_0003"} <= below


def test_merge_revision_joins_review_and_trust() -> None:
    rev = _script().get_revision("demoday_0001")
    assert rev is not None
    assert set(rev.down_revision) == {"review_0001", "trust_0001"}

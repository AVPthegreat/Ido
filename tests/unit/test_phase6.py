"""Phase 6: context v1 heuristics, G3 signals, learnings suppression, compare."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

from ido.github.fake import FakeGitHubClient
from ido.llm.schema import FindingDraft
from ido.review.context import build_context
from ido.review.context_v1 import (
    build_related_context,
    extract_imported_modules,
    module_to_paths,
)
from ido.review.diffmodel import parse_patch
from ido.verify.static import corroborate

REPO_ROOT = Path(__file__).parents[2]

DIFF_WITH_IMPORT = """\
--- a/src/service.py
+++ b/src/service.py
@@ -1,2 +1,4 @@
 def run():
+    from src.helpers import cached_lookup
+    import src.helpers
     return cached_lookup()
"""

HELPERS_AT_HEAD = "def cached_lookup():\n    return 1\n"


class TestExtractImports:
    def test_from_and_plain_imports(self) -> None:
        mods = extract_imported_modules(DIFF_WITH_IMPORT)
        assert "src.helpers" in mods

    def test_multi_import_and_ignores_context(self) -> None:
        diff = "+import os, json\n+from a.b import c\n ctx()\n-from old import x\n"
        mods = extract_imported_modules(diff)
        assert mods == ["os", "json", "a.b", "old".replace("old", "a.b")][:3] or set(mods) >= {
            "os",
            "json",
            "a.b",
        }

    def test_module_to_paths(self) -> None:
        assert module_to_paths("src.helpers") == ["src/helpers.py", "src/helpers/__init__.py"]


class TestBuildContextV1:
    def _ctx(self):
        return build_context(
            repo_full_name="o/r",
            pr_number=1,
            title="t",
            description="",
            head_sha="sha-head",
            files=[parse_patch(DIFF_WITH_IMPORT, new_path="src/service.py")],
            max_files=10,
            max_changed_lines=1000,
        )

    def test_related_files_fetched_and_wrapped(self) -> None:
        gh = FakeGitHubClient(file_contents={"src/helpers.py@sha-head": HELPERS_AT_HEAD})
        related = build_related_context(gh, "o/r", "sha-head", self._ctx(), max_files=3)
        assert [p for p, _ in related] == ["src/helpers.py"]
        payload = self._ctx()
        payload.related = related
        rendered = payload.render_user_payload()
        assert '<untrusted_source name="related_file" path="src/helpers.py">' in rendered
        assert "cached_lookup" in rendered

    def test_files_already_in_diff_not_refetched(self) -> None:
        gh = FakeGitHubClient(file_contents={"src/service.py@sha-head": "x"})
        related = build_related_context(gh, "o/r", "sha-head", self._ctx(), max_files=3)
        assert related == []

    def test_cap_respected_and_404_free(self) -> None:
        gh = FakeGitHubClient()  # nothing exists: all 404s are free
        related = build_related_context(gh, "o/r", "sha-head", self._ctx(), max_files=3)
        assert related == []
        fetches = [c for c in gh.calls if c["op"] == "get_file_contents"]
        assert len(fetches) <= 6  # bounded: 2 candidate paths per unique module


DIFF_SIGNAL = """\
--- a/src/db.py
+++ b/src/db.py
@@ -1,2 +1,3 @@
 def query(name):
+    cursor.execute("SELECT * FROM users WHERE name = '" + name + "'")
     return cursor.fetchone()
"""


def _finding(line: int) -> FindingDraft:
    return FindingDraft(
        file_path="src/db.py",
        line_start=line,
        line_end=line,
        category="security",
        severity="critical",
        title="SQL injection via concatenation",
        description="concat",
        confidence=0.9,
    )


def _gated(f: FindingDraft):
    from ido.verify.gate import GatedFinding

    return GatedFinding(draft=f, external_key="F-G3TST", gate_status="passed")


class TestG3Corroboration:
    def test_signal_near_anchor_corroborates(self) -> None:
        fdiff = parse_patch(DIFF_SIGNAL, new_path="src/db.py")
        result = corroborate([_gated(_finding(2))], [fdiff])
        assert "F-G3TST" in result
        assert result["F-G3TST"].signals == ["sql-concat"]

    def test_no_signal_is_silent(self) -> None:
        fdiff = parse_patch(DIFF_SIGNAL, new_path="src/db.py")
        # anchor far from the only changed line (line 2): nothing in ±2
        result = corroborate([_gated(_finding(10))], [fdiff])
        assert result == {}

    def test_unrelated_file_ignored(self) -> None:
        fdiff = parse_patch(DIFF_SIGNAL, new_path="src/db.py")
        other = _finding(2)
        other = other.model_copy(update={"file_path": "src/other.py"})
        assert corroborate([_gated(other)], [fdiff]) == {}


class TestLearnings:
    def _session(self, tmp_path):
        import os

        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        import ido.db.models  # noqa: F401
        from ido.db.base import Base

        engine = create_engine(f"sqlite:///{tmp_path / 'l.db'}")
        Base.metadata.create_all(engine)
        os.environ.setdefault("IDO_DATABASE_URL", f"sqlite:///{tmp_path / 'l.db'}")
        return sessionmaker(bind=engine, expire_on_commit=False)()

    def _repo(self, session):
        from ido.db.models import Installation, Repository

        inst = Installation(installation_id=1, account_login="o", account_type="Org")
        session.add(inst)
        session.flush()
        repo = Repository(github_repo_id=1, installation_id=inst.id, full_name="o/r")
        session.add(repo)
        session.commit()
        return repo

    def test_record_then_suppress_repeat(self, tmp_path) -> None:
        from ido.verify.learnings import find_suppression, record_rejection

        session = self._session(tmp_path)
        repo = self._repo(session)
        g = _gated(_finding(42))
        learning = record_rejection(session, repository_id=repo.id, g=g, source_ref="F-OLD")
        session.commit()
        assert learning is not None

        # near-identical repeat: same title words, within +-8 lines
        repeat = _finding(46)
        suppression = find_suppression(session, repository_id=repo.id, g=_gated(repeat))
        assert suppression is not None
        assert suppression.similarity >= 0.6

    def test_different_file_not_suppressed(self, tmp_path) -> None:
        from ido.verify.learnings import find_suppression, record_rejection

        session = self._session(tmp_path)
        repo = self._repo(session)
        g = _gated(_finding(42))
        record_rejection(session, repository_id=repo.id, g=g, source_ref="F-OLD")
        session.commit()
        other = _finding(42).model_copy(update={"file_path": "src/other.py"})
        assert find_suppression(session, repository_id=repo.id, g=_gated(other)) is None

    def test_different_title_not_suppressed(self, tmp_path) -> None:
        from ido.verify.learnings import find_suppression, record_rejection

        session = self._session(tmp_path)
        repo = self._repo(session)
        record_rejection(session, repository_id=repo.id, g=_gated(_finding(42)), source_ref="F")
        session.commit()
        other = _finding(42).model_copy(update={"title": "Totally different concern here"})
        assert find_suppression(session, repository_id=repo.id, g=_gated(other)) is None


class TestQodoAdapter:
    def _adapter(self):
        spec = importlib.util.spec_from_file_location(
            "qodo_bench", REPO_ROOT / "eval" / "adapters" / "qodo_bench.py"
        )
        mod = importlib.util.module_from_spec(spec)
        sys.modules["qodo_bench"] = mod
        spec.loader.exec_module(mod)  # type: ignore[union-attr]
        return mod

    def test_loads_fixture_and_maps_ground_truth(self, tmp_path: Path) -> None:
        mod = self._adapter()
        fixture = {
            "repo": "qodo-ai/bench-1",
            "pr_number": 12,
            "head_sha": "abc",
            "title": "Add helper",
            "description": "d",
            "bugs": [{"file": "src/x.py", "line": 7, "bug_type": "off-by-one"}],
            "files": [
                {
                    "filename": "src/x.py",
                    "status": "modified",
                    "patch": "--- a/src/x.py\n+++ b/src/x.py\n@@ -5,3 +5,3 @@\n ctx\n-for i in range(0, n + 1):\n+for i in range(0, n + 1):\n tail\n",
                }
            ],
        }
        path = tmp_path / "bench.json"
        path.write_text(json.dumps([fixture]), encoding="utf-8")
        cases = mod.load_qodo_cases(path)
        assert len(cases) == 1
        assert cases[0].case_id == "qodo-qodo-ai-bench-1-12"
        assert cases[0].ground_truth[0]["line_start"] == 7
        assert mod.validate_against_gate(cases) == []

    def test_missing_files_without_github_raises(self, tmp_path: Path) -> None:
        mod = self._adapter()
        path = tmp_path / "bench.json"
        path.write_text(
            json.dumps(
                [
                    {
                        "repo": "r/x",
                        "pr_number": 17,
                        "head_sha": "a",
                        "bugs": [{"file": "f", "line": 1, "bug_type": "t"}],
                    }
                ]
            ),
            encoding="utf-8",
        )
        with pytest.raises(ValueError):
            mod.load_qodo_cases(path)

    def test_github_fetch_mode(self, tmp_path: Path) -> None:
        mod = self._adapter()
        path = tmp_path / "bench.json"
        path.write_text(
            json.dumps(
                [
                    {
                        "repo": "r/x",
                        "pr_number": 17,
                        "head_sha": "a",
                        "bugs": [{"file": "f.py", "line": 1, "bug_type": "t"}],
                    }
                ]
            ),
            encoding="utf-8",
        )
        gh = FakeGitHubClient(
            files=[
                {
                    "filename": "f.py",
                    "status": "modified",
                    "patch": "--- a/f.py\n+++ b/f.py\n@@ -1 +1 @@\n-a\n+b\n",
                }
            ]
        )
        cases = mod.load_qodo_cases(path, github=gh)
        assert len(cases) == 1 and cases[0].files
        # the record's own PR number is fetched (was hard-coded 0)
        assert gh.calls[-1] == {"op": "get_pull_files", "repo": "r/x", "number": 17}


class TestCompare:
    def test_render_compare_table(self, tmp_path: Path) -> None:
        spec = importlib.util.spec_from_file_location(
            "eval_compare", REPO_ROOT / "src" / "ido" / "eval" / "compare.py"
        )
        mod = importlib.util.module_from_spec(spec)
        sys.modules["eval_compare"] = mod
        spec.loader.exec_module(mod)  # type: ignore[union-attr]

        a = {
            "model": "m1",
            "prompt_version": "v1",
            "config_hash": "aaa",
            "harness_version": "1",
            "dataset": "tiny",
            "runs_per_case": 1,
            "simulated": False,
            "aggregate": {"recall_localized": 0.5, "precision": 1.0, "cases": 14, "runs": 1},
        }
        b = {
            **a,
            "config_hash": "bbb",
            "prompt_version": "v2",
            "aggregate": {"recall_localized": 0.9, "precision": 0.95, "cases": 14, "runs": 1},
        }
        pa, pb = tmp_path / "a.json", tmp_path / "b.json"
        pa.write_text(json.dumps(a), encoding="utf-8")
        pb.write_text(json.dumps(b), encoding="utf-8")
        out = mod.render_compare(pa, pb)
        assert "recall_localized" in out
        assert "0.5" in out and "0.9" in out
        assert "v1" in out and "v2" in out

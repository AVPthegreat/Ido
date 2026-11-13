"""Eval harness end-to-end: load cases, replay pipeline, score, report, persist."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from ido.eval.harness import load_cases, run_eval
from ido.eval.scoring import score_case
from ido.llm.client import FakeLLM
from ido.llm.schema import ReviewerOutput

DATASET = Path(__file__).parents[2] / "eval" / "datasets" / "tiny"


class TestLoadCases:
    def test_loads_all_cases_sorted(self) -> None:
        cases = load_cases(DATASET)
        assert len(cases) == 14
        ids = [c.case_id for c in cases]
        assert ids == sorted(ids)
        planted = [c for c in cases if c.bug_type != "clean"]
        assert len(planted) == 12  # 10 plan bug types + TS variant + resource leak
        assert all(c.ground_truth or c.bug_type == "clean" for c in cases)

    def test_missing_dir_raises(self, tmp_path: Path) -> None:
        with pytest.raises(FileNotFoundError):
            load_cases(tmp_path / "nope")


class TestOracleSignatures:
    """The oracle must 'find' each planted bug in its own case."""

    def test_oracle_catches_all_planted_bugs(self) -> None:
        from ido.llm.oracle import OracleLLM
        from ido.review.context import build_context
        from ido.review.diffmodel import parse_files

        oracle = OracleLLM()
        cases = [c for c in load_cases(DATASET) if c.bug_type != "clean"]
        for case in cases:
            files = parse_files(case.files)
            ctx = build_context(
                repo_full_name="eval/x",
                pr_number=1,
                title=case.pr_title,
                description=case.pr_description,
                head_sha="e" * 40,
                files=files,
                max_files=10,
                max_changed_lines=1000,
            )
            output, _ = oracle.structured(
                system="s", user=ctx.render_user_payload(), schema=ReviewerOutput
            )
            score = score_case(
                case.case_id,
                case.ground_truth,
                [
                    {"external_key": f"t{i}", "file_path": d.file_path, "line_start": d.line_start}
                    for i, d in enumerate(output.findings)
                ],
            )
            assert score.bugs_caught_localized == len(case.ground_truth), (
                f"oracle missed a bug in {case.case_id}: {[h.line_delta for h in score.bug_hits]}"
            )

    def test_oracle_stays_silent_on_clean_cases(self) -> None:
        from ido.llm.oracle import OracleLLM
        from ido.review.context import build_context
        from ido.review.diffmodel import parse_files

        oracle = OracleLLM()
        for case in load_cases(DATASET):
            if case.bug_type != "clean":
                continue
            ctx = build_context(
                repo_full_name="eval/x",
                pr_number=1,
                title=case.pr_title,
                description=case.pr_description,
                head_sha="e" * 40,
                files=parse_files(case.files),
                max_files=10,
                max_changed_lines=1000,
            )
            output, _ = oracle.structured(
                system="s", user=ctx.render_user_payload(), schema=ReviewerOutput
            )
            assert output.findings == [], f"oracle fired on clean case {case.case_id}"


class TestRunEval:
    def test_full_run_writes_reports_and_rows(
        self, db_session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        results_dir = tmp_path / "results"
        outcome = run_eval(
            db_session,
            dataset_dir=DATASET,
            llm=OracleLLMPatched(),
            runs=2,
            results_dir=results_dir,
            simulated=True,
        )
        db_session.expire_all()

        # reports written, simulated-flagged
        assert Path(outcome["markdown_path"]).is_file()
        assert Path(outcome["json_path"]).is_file()
        payload = json.loads(Path(outcome["json_path"]).read_text(encoding="utf-8"))
        assert payload["simulated"] is True
        assert payload["aggregate"]["runs"] == 2
        assert payload["aggregate"]["cases"] == 14
        # oracle is perfect: recall 100% on planted bugs
        assert payload["aggregate"]["recall_localized"] == 1.0

        md = Path(outcome["markdown_path"]).read_text(encoding="utf-8")
        assert "SIMULATED RUN" in md
        assert "oracle-simulated" in md

        # DB rows persisted
        from sqlalchemy import select

        from ido.db.models import EvalCaseResult, EvalRun

        run_row = db_session.scalar(select(EvalRun))
        assert run_row is not None and run_row.simulated is True
        rows = list(db_session.scalars(select(EvalCaseResult)))
        assert len(rows) == 14
        assert {r.case_id for r in rows} >= {"off_by_one_sum", "clean_parse_helper"}

    def test_gates_filter_findings_before_scoring(self, db_session, tmp_path: Path) -> None:
        """A scripted LLM with a hallucinated file must not score as a catch."""
        hallucinated = {
            "findings": [
                {
                    "file_path": "src/elsewhere.py",  # not in the diff
                    "line_start": 1,
                    "line_end": 1,
                    "category": "correctness",
                    "severity": "high",
                    "title": "Ghost finding",
                    "description": "Anchored in a file that does not exist.",
                    "confidence": 0.99,
                },
                {
                    "file_path": "src/billing.py",
                    "line_start": 3,
                    "line_end": 4,
                    "category": "correctness",
                    "severity": "high",
                    "title": "Off-by-one in range",
                    "description": "range(0, n + 1) overruns.",
                    "evidence": ["for i in range(0, n + 1):"],
                    "confidence": 0.9,
                },
            ],
            "summary": "one real, one ghost",
        }
        outcome = run_eval(
            db_session,
            dataset_dir=DATASET,
            llm=FakeLLM([hallucinated] * 14),
            runs=1,
            results_dir=tmp_path / "results",
        )
        entry = next(c for c in outcome["per_case"] if c["case_id"] == "off_by_one_sum")
        assert entry["metrics"]["bugs_caught_localized"] == 1  # ghost didn't score
        assert entry["metrics"]["passed_findings"] == 1  # ghost was gated out


class OracleLLMPatched:
    """OracleLLM with unlimited responses (it's stateless anyway)."""

    def __init__(self) -> None:
        from ido.llm.oracle import OracleLLM

        self._inner = OracleLLM()
        self.model = self._inner.model

    def structured(self, *, system, user, schema, temperature=None):  # type: ignore[no-untyped-def]
        return self._inner.structured(
            system=system, user=user, schema=schema, temperature=temperature
        )

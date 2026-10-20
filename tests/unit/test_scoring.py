"""Scoring: association rules, metrics, medians, aggregation."""

from __future__ import annotations

from ido.eval.scoring import aggregate_metrics, median, score_case


def _f(key: str, file: str, line: int) -> dict:
    return {"external_key": key, "file_path": file, "line_start": line, "line_end": line}


class TestScoreCase:
    def test_perfect_hit(self) -> None:
        score = score_case("c", [{"file_path": "a.py", "line_start": 5}], [_f("F-1", "a.py", 5)])
        assert score.bugs_caught_localized == 1
        m = score.to_metrics()
        assert m["recall_localized"] == 1.0
        assert m["precision"] == 1.0
        assert m["false_positives"] == 0

    def test_within_two_lines_counts_as_localized(self) -> None:
        score = score_case("c", [{"file_path": "a.py", "line_start": 5}], [_f("F-1", "a.py", 7)])
        assert score.bugs_caught_localized == 1
        assert score.to_metrics()["recall_localized"] == 1.0

    def test_three_lines_off_is_any_not_localized(self) -> None:
        score = score_case("c", [{"file_path": "a.py", "line_start": 5}], [_f("F-1", "a.py", 8)])
        assert score.bugs_caught_any == 1
        assert score.bugs_caught_localized == 0

    def test_miss(self) -> None:
        score = score_case("c", [{"file_path": "a.py", "line_start": 5}], [])
        assert score.bugs_caught_any == 0
        assert score.to_metrics()["recall_localized"] == 0.0

    def test_wrong_file_is_miss(self) -> None:
        score = score_case("c", [{"file_path": "a.py", "line_start": 5}], [_f("F-1", "b.py", 5)])
        assert score.bugs_caught_any == 0

    def test_extra_finding_is_false_positive(self) -> None:
        score = score_case(
            "c",
            [{"file_path": "a.py", "line_start": 5}],
            [_f("F-1", "a.py", 5), _f("F-2", "a.py", 40)],
        )
        m = score.to_metrics()
        assert m["true_positives"] == 1
        assert m["false_positives"] == 1
        assert m["precision"] == 0.5

    def test_clean_case_no_findings_is_perfect(self) -> None:
        score = score_case("c", [], [])
        m = score.to_metrics()
        assert m["recall_localized"] == 1.0 and m["precision"] == 1.0

    def test_clean_case_with_finding_is_pure_fp(self) -> None:
        score = score_case("c", [], [_f("F-1", "a.py", 2)])
        m = score.to_metrics()
        assert m["false_positives"] == 1
        assert m["precision"] == 0.0

    def test_one_finding_cannot_match_two_bugs(self) -> None:
        score = score_case(
            "c",
            [
                {"file_path": "a.py", "line_start": 5},
                {"file_path": "a.py", "line_start": 6},
            ],
            [_f("F-1", "a.py", 5)],
        )
        assert score.bugs_caught_localized == 1  # second bug left unmatched


class TestMedianAndAggregate:
    def test_median_odd_even(self) -> None:
        assert median([3.0, 1.0, 2.0]) == 2.0
        assert median([4.0, 1.0, 2.0, 3.0]) == 2.5
        assert median([]) == 0.0

    def test_aggregate_takes_medians_across_runs(self) -> None:
        runs = [
            [{"recall_localized": 0.0, "latency_ms": 100.0}],
            [{"recall_localized": 1.0, "latency_ms": 300.0}],
            [{"recall_localized": 1.0, "latency_ms": 200.0}],
        ]
        agg = aggregate_metrics(runs)
        assert agg["recall_localized"] == 1.0
        assert agg["latency_ms"] == 200.0
        assert agg["cases"] == 1 and agg["runs"] == 3

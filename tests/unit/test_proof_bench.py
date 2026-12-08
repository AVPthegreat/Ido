"""Bench metric for proof-carrying findings: proven precision (APPROVAL P0-1)."""

from __future__ import annotations

from ido.bench.metrics import CaseResult, aggregate, proof_metrics, score_case


def _posted(line: int, proof: str | None) -> dict:
    return {
        "file_path": "a.py",
        "line_start": line,
        "line_end": line,
        "category": "correctness",
        "agent": "logic",
        "evidence": [],
        "proof": proof,
    }


def _case(case_id: str, bugs: list[dict], posted: list[dict]) -> CaseResult:
    r = CaseResult(
        case_id=case_id, split="s", group="g", bugs=bugs, posted=posted, latency_ms=1, cost_usd=0
    )
    return score_case(r, [])


def test_proven_precision_and_share() -> None:
    bug = {"file_path": "a.py", "line_start": 10, "line_end": 10}
    results = [
        # proven and real (TP), not proven but real... one bug matches one comment
        _case("c1", [bug], [_posted(10, "proven"), _posted(40, "not_proven")]),
        # proven but wrong: a false PROVEN (no bug on this PR)
        _case("c2", [], [_posted(5, "proven")]),
        # proof off / skipped: never counted as proven or attempted
        _case("c3", [], [_posted(7, None), _posted(8, "skipped"), _posted(9, "error")]),
    ]
    m = proof_metrics(results)
    assert m["proven"] == 2
    assert m["proven_tp"] == 1
    assert m["proven_precision"] == 0.5
    assert m["proven_share"] == round(2 / 6, 4)
    assert m["proof_attempted"] == 4
    assert m["proof_rate"] == 0.5
    agg = aggregate(results)
    assert agg["proven_precision"] == 0.5 and agg["posted"] == 6


def test_no_proofs_is_none_not_zero() -> None:
    m = proof_metrics([_case("c", [], [_posted(1, None)])])
    assert m["proven"] == 0 and m["proven_precision"] is None and m["proof_rate"] is None

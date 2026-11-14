"""Offline G0 simulation on a run that recorded raw drafts (quality v2).

    PYTHONPATH=src python scripts/improve_gate_sim.py RUN.json [config] [window] [max_lines]

`ido eval run` stores every raw draft per case (`drafts`). This replays the
real `run_gate` on them for gate policy v1/v2 and several confidence floors,
with no LLM call, and scores the result exactly as the bench does. Used ONLY
on the tuning split to choose the floor (0.65 for the v3 prompt); never to
pick settings from held-out results. Single-pipeline runs only (multi adds the
verifier and judge after the gate).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from ido.bench.metrics import CaseResult, aggregate, score_case
from ido.llm.schema import FindingDraft
from ido.review.diffmodel import parse_files
from ido.review.surrounding import render_file
from ido.verify.gate import run_gate

DATASET = Path("eval/datasets/real_v2/cases")


def simulate(
    report: dict,
    config: str = "single",
    policy: str = "v1",
    min_conf: float = 0.55,
    window: int = 0,
    max_lines: int = 200,
    max_inline: int = 8,
) -> list[CaseResult]:
    results = []
    for row in report["configs"][config]["cases"]:
        case = json.loads((DATASET / f"{row['case_id']}.json").read_text())
        files = parse_files(case["files"])
        drafts = []
        for d in row.get("drafts", []):
            try:
                drafts.append(FindingDraft(**{k: v for k, v in d.items() if k != "stage"}))
            except ValueError:
                continue
        extra = {}
        if window:
            for fd in files:
                content = case["head_files"].get(fd.new_path)
                sf = render_file(fd, content, window, max_lines) if content else None
                if sf:
                    extra[fd.new_path] = "\n".join(sf.lines)
        gate = run_gate(
            drafts,
            files,
            min_confidence=min_conf,
            max_inline_comments=max_inline,
            extra_evidence=extra,
            policy=policy,
        )
        posted = [
            {
                "file_path": g.draft.file_path,
                "line_start": g.draft.line_start,
                "line_end": g.draft.line_end,
                "evidence": g.draft.evidence,
            }
            for g in gate.postable[:max_inline]
        ]
        result = CaseResult(
            case_id=row["case_id"],
            split=row["split"],
            group=row["group"],
            bugs=case["ground_truth"],
            posted=posted,
            latency_ms=1.0,
            cost_usd=row.get("cost_usd") or 0.0,
        )
        score_case(result, case["files"])
        results.append(result)
    return results


def main() -> None:
    report = json.loads(Path(sys.argv[1]).read_text())
    config = sys.argv[2] if len(sys.argv) > 2 else "single"
    window = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    max_lines = int(sys.argv[4]) if len(sys.argv) > 4 else 200
    for policy in ("v1", "v2"):
        for floor in (0.5, 0.55, 0.6, 0.65, 0.7):
            a = aggregate(simulate(report, config, policy, floor, window, max_lines))
            print(
                f"gate {policy} floor {floor:.2f}: P={a['precision']} R={a['recall']} "
                f"F1={a['f1']} clean flagged={a['fpr_clean_prs']} tp={a['tp']} fp={a['fp']}"
            )


if __name__ == "__main__":
    main()

"""Cost forecast for a real Martian run, made without a single paid call.

Ido's side: every selected PR is reviewed once with the offline fake provider
(BenchFakeLLM). Its prompt-token counts (chars/4) are real prompt sizes, so
each stage's prompt tokens are priced with the model the worker would route
that stage to (`model_for_role`). Completion tokens are assumed per call. The
fake triage runs two specialists; a real triage can run all six, and real
findings make verifier/judge prompts longer, so the high bound multiplies the
measured tokens by `HIGH_MULTIPLIER`.

Judge side (Martian's steps 2, 2.5, 3): per PR one extraction call, one dedup
call and (golden comments x Ido candidates) judge calls, priced with the judge
price you pass. Candidates per PR are assumed (low/high).

The real run refuses to start when the HIGH estimate passes --max-usd.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass

from ido.bench.pricing import cost_usd

HIGH_MULTIPLIER = 3.0
COMPLETION_TOKENS_PER_CALL = 700
CANDIDATES_PER_PR = (5, 10)  # low, high
# prompt sizes of Martian's templates (tokens, rounded up)
EXTRACT_TEMPLATE_TOKENS = 330
DEDUP_TEMPLATE_TOKENS = 380
JUDGE_TEMPLATE_TOKENS = 200
TOKENS_PER_CANDIDATE_TEXT = 45
TOKENS_PER_POSTED_COMMENT = 260
JUDGE_COMPLETION_TOKENS = 80


def stage_role(stage: str) -> str:
    """RecordingLLM stage name -> router role."""
    from ido.llm.router import SPECIALIST_AGENT

    if stage.startswith("specialist:"):
        return SPECIALIST_AGENT.get(stage.split(":", 1)[1], "quality")
    return stage if stage in {"triage", "verifier", "judge", "reviewer"} else "reviewer"


@dataclass
class CostEstimate:
    prs: int
    pipeline_low_usd: float
    pipeline_high_usd: float
    judge_low_usd: float
    judge_high_usd: float
    judge_calls_low: int
    judge_calls_high: int
    per_stage: dict[str, dict]
    unknown_price_models: list[str]

    @property
    def total_low_usd(self) -> float:
        return self.pipeline_low_usd + self.judge_low_usd

    @property
    def total_high_usd(self) -> float:
        return self.pipeline_high_usd + self.judge_high_usd

    @property
    def per_case_high_usd(self) -> float:
        return self.pipeline_high_usd / self.prs if self.prs else 0.0

    def to_dict(self) -> dict:
        return {
            **asdict(self),
            "total_low_usd": round(self.total_low_usd, 4),
            "total_high_usd": round(self.total_high_usd, 4),
        }

    def render(self, max_usd: float | None = None) -> str:
        lines = [
            f"Cost estimate for {self.prs} PRs (no paid call was made):",
            f"  Ido review pipeline   ${self.pipeline_low_usd:.2f} - ${self.pipeline_high_usd:.2f}",
            f"  Martian judge         ${self.judge_low_usd:.2f} - ${self.judge_high_usd:.2f}"
            f"  ({self.judge_calls_low}-{self.judge_calls_high} judge calls)",
            f"  TOTAL                 ${self.total_low_usd:.2f} - ${self.total_high_usd:.2f}",
        ]
        if self.unknown_price_models:
            lines.append(
                "  models without a price (charged at the conservative unknown rate): "
                + ", ".join(self.unknown_price_models)
            )
        if max_usd is not None:
            verdict = "within" if self.total_high_usd <= max_usd else "OVER"
            lines.append(f"  hard cap --max-usd ${max_usd:.2f}: high estimate is {verdict} the cap")
        return "\n".join(lines)


def _price_tokens(model: str, prompt: int, completion: int, unknown: set[str]) -> float:
    c = cost_usd(model, prompt, completion)
    if c is not None:
        return c
    from ido.core.config import get_settings

    s = get_settings()
    unknown.add(model)
    return (
        prompt * s.llm_unknown_input_usd_per_mtok + completion * s.llm_unknown_output_usd_per_mtok
    ) / 1_000_000


def estimate_pipeline(stages: dict[str, dict]) -> tuple[float, dict[str, dict], list[str]]:
    """stages: merged CaseResult.stages of the fake run (calls, prompt_tokens)."""
    from ido.llm.router import model_for_role

    unknown: set[str] = set()
    per_stage: dict[str, dict] = {}
    total = 0.0
    for stage, row in sorted(stages.items()):
        model = model_for_role(stage_role(stage))
        completion = row["calls"] * COMPLETION_TOKENS_PER_CALL
        usd = _price_tokens(model, row["prompt_tokens"], completion, unknown)
        per_stage[stage] = {
            "model": model,
            "calls": row["calls"],
            "prompt_tokens": row["prompt_tokens"],
            "completion_tokens_assumed": completion,
            "usd": round(usd, 6),
        }
        total += usd
    return total, per_stage, sorted(unknown)


def estimate_judge(
    golden_per_pr: list[int],
    *,
    input_usd_per_mtok: float,
    output_usd_per_mtok: float,
    candidates: int,
) -> tuple[float, int]:
    """(usd, judge calls) for Martian's steps 2, 2.5 and 3 at `candidates` per PR."""

    def usd(prompt: int, completion: int) -> float:
        return (prompt * input_usd_per_mtok + completion * output_usd_per_mtok) / 1_000_000

    total, calls = 0.0, 0
    for golden in golden_per_pr:
        posted_text = candidates * TOKENS_PER_POSTED_COMMENT
        total += usd(EXTRACT_TEMPLATE_TOKENS + posted_text, candidates * TOKENS_PER_CANDIDATE_TEXT)
        total += usd(DEDUP_TEMPLATE_TOKENS + candidates * TOKENS_PER_CANDIDATE_TEXT, 60)
        n = golden * candidates
        calls += n
        total += n * usd(
            JUDGE_TEMPLATE_TOKENS + 2 * TOKENS_PER_CANDIDATE_TEXT, JUDGE_COMPLETION_TOKENS
        )
    return total, calls


def build_estimate(
    stages: dict[str, dict],
    golden_per_pr: list[int],
    *,
    judge_input_usd_per_mtok: float,
    judge_output_usd_per_mtok: float,
) -> CostEstimate:
    pipe, per_stage, unknown = estimate_pipeline(stages)
    lo, hi = CANDIDATES_PER_PR
    j_lo, calls_lo = estimate_judge(
        golden_per_pr,
        input_usd_per_mtok=judge_input_usd_per_mtok,
        output_usd_per_mtok=judge_output_usd_per_mtok,
        candidates=lo,
    )
    j_hi, calls_hi = estimate_judge(
        golden_per_pr,
        input_usd_per_mtok=judge_input_usd_per_mtok,
        output_usd_per_mtok=judge_output_usd_per_mtok,
        candidates=hi,
    )
    return CostEstimate(
        prs=len(golden_per_pr),
        pipeline_low_usd=round(pipe, 4),
        pipeline_high_usd=round(pipe * HIGH_MULTIPLIER, 4),
        judge_low_usd=round(j_lo, 4),
        judge_high_usd=round(j_hi, 4),
        judge_calls_low=calls_lo,
        judge_calls_high=calls_hi,
        per_stage=per_stage,
        unknown_price_models=unknown,
    )

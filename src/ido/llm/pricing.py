"""USD cost of one LLM call (TRD "Cost Analysis", BR-009 cost constraint).

    cost = prompt_tokens x input_rate + completion_tokens x output_rate

Rates come from, in order:
  1. IDO_LLM_PRICE_OVERRIDES (JSON, USD per 1M tokens) - the operator's word;
  2. LiteLLM's maintained price map (litellm.model_cost);
  3. a deliberately expensive fallback rate for unknown models, so a model
     missing from the map can never make spend look free and slip past a cap.

Prompt-cache reads/writes are priced at the plain input rate here. That
over-counts slightly when provider caching hits, which is the safe direction
for a budget.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from functools import lru_cache

from ido.core.config import get_settings

logger = logging.getLogger("ido.llm.pricing")

PER_MTOK = 1_000_000


@dataclass(frozen=True)
class Rate:
    input_per_token: float
    output_per_token: float
    source: str  # override | litellm | fallback


@lru_cache(maxsize=4)
def _overrides(raw: str) -> dict[str, Rate]:
    if not raw.strip():
        return {}
    try:
        data = json.loads(raw)
        return {
            model: Rate(float(v["input"]) / PER_MTOK, float(v["output"]) / PER_MTOK, "override")
            for model, v in data.items()
        }
    except (ValueError, KeyError, TypeError, AttributeError):
        logger.error("IDO_LLM_PRICE_OVERRIDES is not valid JSON {model: {input, output}}")
        return {}


def _litellm_rate(model: str) -> Rate | None:
    try:
        import litellm
    except ImportError:  # pragma: no cover - litellm is a hard dependency
        return None
    candidates = [model]
    if "/" in model:
        candidates.append(model.split("/", 1)[1])
    for name in candidates:
        info = litellm.model_cost.get(name)
        if info and "input_cost_per_token" in info and "output_cost_per_token" in info:
            return Rate(
                float(info["input_cost_per_token"]),
                float(info["output_cost_per_token"]),
                "litellm",
            )
    return None


def rate_for(model: str) -> Rate:
    settings = get_settings()
    overrides = _overrides(settings.llm_price_overrides)
    if model in overrides:
        return overrides[model]
    found = _litellm_rate(model)
    if found is not None:
        return found
    return Rate(
        settings.llm_unknown_input_usd_per_mtok / PER_MTOK,
        settings.llm_unknown_output_usd_per_mtok / PER_MTOK,
        "fallback",
    )


def cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    rate = rate_for(model)
    return prompt_tokens * rate.input_per_token + completion_tokens * rate.output_per_token


def estimate_tokens(text: str) -> int:
    """Cheap pre-call token estimate (~4 chars/token), used only for budget checks."""
    return max(1, len(text) // 4)

"""USD prices per million tokens, for cost per review.

Defaults are the Anthropic first-party list prices as of 2026-11 (input,
output). Any other model, or a different contract price, is set with
IDO_LLM_PRICES='{"model-id": [input_per_mtok, output_per_mtok], ...}'.
A model without a price yields cost None ("unknown"), never a guessed 0.
"""

from __future__ import annotations

import json
import os

DEFAULT_PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.00, 20.00),
    "claude-sonnet-5-5": (2.00, 10.00),
    "claude-haiku-5-5": (0.10, 0.50),
    "claude-fable-5-2": (8.00, 40.00),
}


def price_table() -> dict[str, tuple[float, float]]:
    table = dict(DEFAULT_PRICES)
    raw = os.environ.get("IDO_LLM_PRICES", "")
    if raw:
        for model, pair in json.loads(raw).items():
            table[model] = (float(pair[0]), float(pair[1]))
    return table


def _lookup(model: str, table: dict[str, tuple[float, float]]) -> tuple[float, float] | None:
    if model in table:
        return table[model]
    # provider-prefixed ids, e.g. "anthropic/claude-sonnet-5-5"
    tail = model.rsplit("/", 1)[-1]
    return table.get(tail)


def cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> float | None:
    if prompt_tokens == 0 and completion_tokens == 0:
        return 0.0
    price = _lookup(model, price_table())
    if price is None:
        return None
    return (prompt_tokens * price[0] + completion_tokens * price[1]) / 1_000_000

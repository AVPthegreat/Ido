"""LLM client on LiteLLM with strict structured output (TRD: LiteLLM adapter).

Design:
- `LLMClient` protocol: one method, `structured(system, user, schema)`; every
  agent depends only on this (dependency injection; tests pass FakeLLM).
- `LiteLLMClient` calls `litellm.completion`, so the provider is one model
  string away ("anthropic/claude-haiku-5-5", "openai/gpt-4o-mini", ...).
- Structured output = JSON contract in the prompt + strict pydantic
  validation. On a contract violation the reply is first SALVAGED (`salvage`:
  over-long strings and lists trimmed to the contract, single invalid list
  items dropped; code fields never cut), so one 3,000-character description
  cannot wipe out every other finding of the review; only if that fails do we make exactly ONE
  repair re-ask with the validation errors appended, then degrade gracefully
  (empty result, `usage.degraded=True`, never a crash). Items lost on the way
  are counted in `usage.dropped_items`; the pipelines treat degraded or any
  dropped item as an INCOMPLETE review.
- Transport: per-call timeout; retries with exponential backoff + jitter on
  429 / 5xx / connection errors / timeouts; auth and bad-request errors fail
  at once. After retries, an optional IDO_LLM_FALLBACK_MODEL gets one try.
- Cost: every call's USD cost is computed (ido.llm.pricing) and returned in
  LLMUsage; budget enforcement wraps clients in ido.llm.budget.
- Optional disk cache keyed by (model, schema, system, user): dev/test/eval
  loops become free and deterministic. Cache hits cost $0.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol, TypeVar, get_args, get_origin

from pydantic import BaseModel, ValidationError

from ido.core.config import get_settings
from ido.llm.pricing import cost_usd
from ido.llm.schema import LLMUsage

logger = logging.getLogger("ido.llm")

T = TypeVar("T", bound=BaseModel)


class LLMError(Exception):
    pass


def _extract_json(content: str) -> dict:
    """Pull the first JSON object out of a completion (handles ```json fences)."""
    text = content.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lower().startswith("json"):
            text = text[4:]
        text = text.strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end <= start:
        raise LLMError(f"no JSON object in completion: {content[:120]!r}")
    return json.loads(text[start : end + 1])


def _max_length(field: Any) -> int | None:
    for meta in getattr(field, "metadata", ()):
        limit = getattr(meta, "max_length", None)
        if isinstance(limit, int):
            return limit
    return None


def _is_code(field: Any) -> bool:
    extra = getattr(field, "json_schema_extra", None)
    return isinstance(extra, dict) and bool(extra.get("ido_code"))


def _item_model(annotation: Any) -> type[BaseModel] | None:
    """`X` for a `list[X]` field whose items are pydantic models."""
    if get_origin(annotation) is not list:
        return None
    args = get_args(annotation)
    if args and isinstance(args[0], type) and issubclass(args[0], BaseModel):
        return args[0]
    return None


def _fit(model: type[BaseModel], data: Any, dropped: list[int] | None = None) -> Any:
    """`data` trimmed to `model`'s length limits; invalid list items dropped
    (one entry appended to `dropped` per item lost, trimmed lists included).

    Code fields (``CODE_FIELD`` in ido.llm.schema) are never cut: an over-long one
    is removed so it falls back to its default (no fix, or "no safe fix" for a
    patch); an over-long list of quotes keeps whole quotes only."""
    dropped = [] if dropped is None else dropped
    if not isinstance(data, dict):
        return data
    out = dict(data)
    for name, field in model.model_fields.items():
        key = field.alias or name
        if key not in out:
            continue
        value = out[key]
        limit = _max_length(field)
        if isinstance(value, str) and limit is not None and len(value) > limit:
            if _is_code(field):
                del out[key]  # never half a patch: the field's default instead
                continue
            value = value[: max(0, limit - 1)] + "…"
        elif isinstance(value, list):
            item_model = _item_model(field.annotation)
            if item_model is not None:
                kept = []
                for item in value:
                    fitted = _fit(item_model, item, dropped)
                    try:
                        item_model.model_validate(fitted)
                    except ValidationError:
                        dropped.append(1)  # this one item is broken, not the whole answer
                        continue
                    kept.append(fitted)
                value = kept
            if limit is not None and len(value) > limit:
                if item_model is not None:
                    dropped.extend([1] * (len(value) - limit))
                value = value[:limit]
        out[key] = value
    return out


def salvage(schema: type[T], data: Any) -> tuple[T | None, int]:
    """(the contract-valid part of a reply that broke the contract or None,
    how many list items it had to drop)."""
    dropped: list[int] = []
    try:
        return schema.model_validate(_fit(schema, data, dropped)), len(dropped)
    except ValidationError:
        return None, len(dropped)


class LLMClient(Protocol):
    def structured(
        self, *, system: str, user: str, schema: type[T], temperature: float | None = None
    ) -> tuple[T, LLMUsage]: ...


def _retryable_exceptions() -> tuple[type[BaseException], ...]:
    import litellm

    return (
        litellm.RateLimitError,
        litellm.APIConnectionError,
        litellm.Timeout,
        litellm.InternalServerError,
        litellm.ServiceUnavailableError,
        litellm.BadGatewayError,
    )


def _model_info(model: str) -> dict:
    import litellm

    for name in (model, model.split("/", 1)[-1]):
        info = litellm.model_cost.get(name)
        if info:
            return info
    return {}


class LiteLLMClient:
    """One model, one role. Thread-safe (no shared mutable state per call)."""

    def __init__(
        self,
        *,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout: float | None = None,
        cache: bool | None = None,
        max_retries: int | None = None,
        reasoning_effort: str | None = None,
        fallback_model: str | None = None,
        completion: Callable[..., Any] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        settings = get_settings()
        self.model = model or settings.llm_model
        if not self.model:
            from ido.core.errors import ConfigurationError

            raise ConfigurationError("llm_model not configured (IDO_LLM_MODEL)")
        self.api_key = api_key if api_key is not None else settings.llm_api_key
        self.base_url = base_url if base_url is not None else settings.llm_base_url
        self.timeout = timeout if timeout is not None else settings.llm_timeout
        self.cache_enabled = cache if cache is not None else settings.llm_cache
        self.max_retries = max_retries if max_retries is not None else settings.llm_max_retries
        self.reasoning_effort = reasoning_effort
        self.fallback_model = (
            fallback_model if fallback_model is not None else settings.llm_fallback_model
        )
        self.cache_dir = Path(".ido") / "llm-cache"
        self._completion = completion
        self._sleep = sleep

    # -- transport ------------------------------------------------------------

    def _call_completion(self, **kwargs: Any) -> Any:
        if self._completion is not None:
            return self._completion(**kwargs)
        import litellm

        return litellm.completion(**kwargs)

    def _request(self, model: str, messages: list[dict], temperature: float) -> dict[str, Any]:
        settings = get_settings()
        info = _model_info(model)
        kwargs: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "timeout": self.timeout,
            "max_tokens": settings.llm_max_output_tokens,
            "drop_params": True,  # never 400 on a param this provider lacks
        }
        if self.api_key:
            kwargs["api_key"] = self.api_key
        if self.base_url:
            kwargs["api_base"] = self.base_url
        # Claude 5.x models reject non-default sampling params; send only
        # where the model map says they are accepted.
        if info.get("supports_sampling_params", True):
            kwargs["temperature"] = temperature
        if self.reasoning_effort and info.get("supports_reasoning"):
            kwargs["reasoning_effort"] = self.reasoning_effort
        return kwargs

    def _chat_once(
        self, model: str, messages: list[dict], temperature: float
    ) -> tuple[str, LLMUsage]:
        kwargs = self._request(model, messages, temperature)
        retryable = _retryable_exceptions()
        last_error: BaseException | None = None
        for attempt in range(self.max_retries + 1):
            started = time.perf_counter()
            try:
                resp = self._call_completion(**kwargs)
            except retryable as exc:
                last_error = exc
                if attempt < self.max_retries:
                    delay = get_settings().llm_retry_base_seconds * (2**attempt)
                    self._sleep(delay + random.uniform(0, delay / 2))
                continue
            except Exception as exc:  # auth / bad request / not found: no retry
                raise LLMError(f"LLM call rejected ({type(exc).__name__}): {exc}"[:500]) from exc
            latency_ms = (time.perf_counter() - started) * 1000
            content = resp.choices[0].message.content or ""
            raw_usage = getattr(resp, "usage", None)
            prompt_tokens = int(getattr(raw_usage, "prompt_tokens", 0) or 0)
            completion_tokens = int(getattr(raw_usage, "completion_tokens", 0) or 0)
            usage = LLMUsage(
                model=model,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                total_tokens=prompt_tokens + completion_tokens,
                cost_usd=cost_usd(model, prompt_tokens, completion_tokens),
                latency_ms=latency_ms,
                calls=1,
            )
            return content, usage
        raise LLMError(
            f"LLM call failed after {self.max_retries + 1} attempts: "
            f"{type(last_error).__name__}: {last_error}"[:500]
        )

    def _chat(self, messages: list[dict], temperature: float) -> tuple[str, LLMUsage]:
        try:
            return self._chat_once(self.model, messages, temperature)
        except LLMError:
            if not self.fallback_model or self.fallback_model == self.model:
                raise
            logger.warning("model %s failed; trying fallback %s", self.model, self.fallback_model)
            return self._chat_once(self.fallback_model, messages, temperature)

    # -- cache --------------------------------------------------------------------

    def _cache_key(self, schema: type[BaseModel], system: str, user: str) -> Path:
        material = f"{self.model}\x00{schema.__name__}\x00{system}\x00{user}"
        return self.cache_dir / f"{hashlib.sha256(material.encode()).hexdigest()}.json"

    # -- structured -----------------------------------------------------------------

    def structured(
        self, *, system: str, user: str, schema: type[T], temperature: float | None = None
    ) -> tuple[T, LLMUsage]:
        settings = get_settings()
        temp = settings.llm_temperature if temperature is None else temperature

        if self.cache_enabled:
            key = self._cache_key(schema, system, user)
            if key.is_file():
                cached = json.loads(key.read_text(encoding="utf-8"))
                return schema.model_validate(cached["parsed"]), LLMUsage(
                    model=self.model, cached=True
                )

        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ]
        content, usage = self._chat(messages, temp)
        total_usage = usage
        clean = True

        try:
            raw = _extract_json(content)
            parsed = schema.model_validate(raw)
        except ValidationError as first_error:
            salvaged, dropped = salvage(schema, raw)
            if salvaged is not None and not dropped:
                # only too long: trimmed, no second (paid) call
                logger.warning(
                    "model %s broke the %s contract; trimmed to it", self.model, schema.__name__
                )
                parsed = salvaged
                total_usage.repaired = True
                clean = False  # never cache a trimmed answer
            else:
                # items would be lost: ask once more, keep the salvage as the floor
                parsed, total_usage, clean = self._repair(
                    messages,
                    content,
                    first_error,
                    schema,
                    total_usage,
                    floor=salvaged,
                    floor_dropped=dropped,
                )
        except (LLMError, json.JSONDecodeError) as first_error:
            parsed, total_usage, clean = self._repair(
                messages, content, first_error, schema, total_usage
            )

        if self.cache_enabled and clean:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            self._cache_key(schema, system, user).write_text(
                json.dumps({"parsed": parsed.model_dump(mode="json")}), encoding="utf-8"
            )
        return parsed, total_usage

    def _repair(
        self,
        messages: list[dict[str, str]],
        content: str,
        first_error: Exception,
        schema: type[T],
        total_usage: LLMUsage,
        floor: T | None = None,
        floor_dropped: int = 0,
    ) -> tuple[T, LLMUsage, bool]:
        """One repair re-ask, then the best salvage (`floor` or the re-ask's own),
        then an empty result. Returns (parsed, usage, clean).

        A salvage that dropped list items sets ``usage.dropped_items``: the caller
        must not present the result as a complete review (an answer whose every
        item is invalid salvages to an EMPTY, valid object; a PR can prompt for
        that)."""
        messages.append({"role": "assistant", "content": content})
        messages.append(
            {
                "role": "user",
                "content": (
                    "Your previous reply violated the output contract:\n"
                    f"{str(first_error)[:2000]}\n\n"
                    "Return ONLY the corrected JSON object matching the contract. "
                    "No prose, no markdown fences."
                ),
            }
        )
        content, usage2 = self._chat(messages, 0.0)
        total_usage = total_usage + usage2
        second: Any = None
        try:
            second = _extract_json(content)
            parsed = schema.model_validate(second)
            total_usage.repaired = True
            return parsed, total_usage, True
        except (LLMError, json.JSONDecodeError, ValidationError):
            pass
        rescued, rescued_dropped = salvage(schema, second) if second is not None else (None, 0)
        best, lost = (rescued, rescued_dropped) if rescued is not None else (floor, floor_dropped)
        if best is not None:
            logger.warning(
                "model %s broke the %s contract twice; trimmed (%d item(s) dropped)",
                self.model,
                schema.__name__,
                lost,
            )
            total_usage.repaired = True
            total_usage.dropped_items += lost
            return best, total_usage, False
        # Graceful degradation: empty result, never a crash.
        logger.warning("model %s broke the %s contract twice", self.model, schema.__name__)
        total_usage.degraded = True
        return schema(), total_usage, False


class NoLLM:
    """The client used in static-analysis-only mode (IDO_STATIC_ONLY).

    The pipelines skip every agent stage in that mode, so this is never
    called; if it were, it fails like an unavailable model (LLMError), which
    the pipelines already degrade on.
    """

    model = "none (static only)"

    def structured(
        self, *, system: str, user: str, schema: type[T], temperature: float | None = None
    ) -> tuple[T, LLMUsage]:
        raise LLMError("no LLM in static-analysis-only mode (IDO_STATIC_ONLY)")


# Backwards-compatible name: the hand-written OpenAI-compatible HTTP client was
# replaced by LiteLLM (which speaks the same providers and many more).
OpenAICompatibleClient = LiteLLMClient


class FakeLLM:
    """Scripted client for tests: returns queued payloads, records every call.

    `selector(call) -> str | dict` replaces the queue for order-independent
    scripting (the multi pipeline calls the same client from several
    threads); it receives the recorded call dict and returns the response.
    """

    def __init__(
        self,
        responses: list[str | dict | Exception] | None = None,
        *,
        selector: Callable[[dict], str | dict] | None = None,
        cost_per_call: float = 0.0,
    ) -> None:
        self.responses = list(responses or [])
        self.selector = selector
        self.calls: list[dict] = []
        self.model = "fake-model"
        self.cost_per_call = cost_per_call  # lets budget tests spend "money" offline
        self._lock = threading.Lock()

    def structured(
        self, *, system: str, user: str, schema: type[T], temperature: float | None = None
    ) -> tuple[T, LLMUsage]:
        item: str | dict | Exception
        with self._lock:
            call = {
                "system": system,
                "user": user,
                "temperature": temperature,
                "schema": schema.__name__,
            }
            self.calls.append(call)
            if self.selector is not None:
                item = self.selector(call)
            else:
                if not self.responses:
                    raise AssertionError("FakeLLM ran out of scripted responses")
                item = self.responses.pop(0)
        response: str | dict
        if isinstance(item, Exception):
            raise item
        response = json.dumps(item) if isinstance(item, dict) else item
        parsed = schema.model_validate(_extract_json(response))
        usage = LLMUsage(
            model=self.model,
            prompt_tokens=100,
            completion_tokens=50,
            total_tokens=150,
            cost_usd=self.cost_per_call,
            calls=1,
        )
        return parsed, usage

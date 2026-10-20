"""Provider-agnostic LLM client with strict structured output.

Design (plan Sections 7–8):
- `LLMClient` protocol: one method, `structured(system, user, schema)`.
- `OpenAICompatibleClient` speaks the OpenAI chat-completions wire format —
  works against OpenAI, and most providers (Groq, Together, OpenRouter,
  vLLM, Ollama's compat layer) expose the same shape via llm_base_url.
- Structured output = JSON in the prompt + `response_format: json_object`
  where accepted + strict pydantic validation. On validation failure we make
  exactly ONE repair re-ask with the validation errors appended, then degrade
  gracefully (empty result, never a crash).
- Transport retries: 2 extra attempts on 429/5xx with linear backoff.
- Optional disk cache keyed by (model, system, user) hash — dev/test loops
  become free and deterministic.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Protocol, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from ido.core.config import get_settings
from ido.llm.schema import LLMUsage

# "json_object" is widely supported but not universal; providers that reject
# it get a plain call with the contract still enforced by the prompt + pydantic.
_RESPONSE_FORMAT_PROVIDERS_PREFIX = ("api.openai.com",)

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


class LLMClient(Protocol):
    def structured(
        self, *, system: str, user: str, schema: type[T], temperature: float | None = None
    ) -> tuple[T, LLMUsage]: ...


class OpenAICompatibleClient:
    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        cache: bool | None = None,
        http: httpx.Client | None = None,
    ) -> None:
        settings = get_settings()
        self.api_key = api_key if api_key is not None else settings.llm_api_key
        self.base_url = (base_url or settings.llm_base_url or "https://api.openai.com/v1").rstrip(
            "/"
        )
        self.model = model or settings.llm_model
        if not self.model:
            from ido.core.errors import ConfigurationError

            raise ConfigurationError("llm_model not configured (IDO_LLM_MODEL)")
        self.timeout = timeout if timeout is not None else settings.llm_timeout
        self.cache_enabled = cache if cache is not None else settings.llm_cache
        self.cache_dir = Path(".ido") / "llm-cache"
        self._http = http

    @property
    def http(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client()
        return self._http

    def _cache_key(self, system: str, user: str) -> Path:
        digest = hashlib.sha256(f"{self.model}\x00{system}\x00{user}".encode()).hexdigest()
        return self.cache_dir / f"{digest}.json"

    def _chat(self, messages: list[dict], temperature: float) -> tuple[str, LLMUsage]:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        use_json_mode = any(p in self.base_url for p in _RESPONSE_FORMAT_PROVIDERS_PREFIX)
        body: dict = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
        }
        if use_json_mode:
            body["response_format"] = {"type": "json_object"}

        last_error: Exception | None = None
        for attempt in range(3):  # 1 try + 2 retries on 429/5xx
            try:
                resp = self.http.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=body,
                    timeout=self.timeout,
                )
                if resp.status_code in (429, 500, 502, 503, 504):
                    last_error = LLMError(f"provider {resp.status_code}: {resp.text[:200]}")
                    time.sleep(2 * (attempt + 1))
                    continue
                resp.raise_for_status()
                data = resp.json()
                content = data["choices"][0]["message"]["content"] or ""
                raw_usage = data.get("usage") or {}
                usage = LLMUsage(
                    model=data.get("model", self.model),
                    prompt_tokens=raw_usage.get("prompt_tokens", 0),
                    completion_tokens=raw_usage.get("completion_tokens", 0),
                    total_tokens=raw_usage.get("total_tokens", 0),
                )
                return content, usage
            except httpx.HTTPError as exc:
                last_error = exc
                time.sleep(2 * (attempt + 1))
        raise LLMError(f"LLM call failed after retries: {last_error}")

    def structured(
        self, *, system: str, user: str, schema: type[T], temperature: float | None = None
    ) -> tuple[T, LLMUsage]:
        settings = get_settings()
        temp = settings.llm_temperature if temperature is None else temperature

        if self.cache_enabled:
            key = self._cache_key(system, user)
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

        try:
            parsed = schema.model_validate(_extract_json(content))
        except (LLMError, json.JSONDecodeError, ValidationError) as first_error:
            # One repair re-ask: show the model its contract violations.
            messages.append({"role": "assistant", "content": content})
            messages.append(
                {
                    "role": "user",
                    "content": (
                        "Your previous reply violated the output contract:\n"
                        f"{first_error}\n\n"
                        "Return ONLY the corrected JSON object matching the contract. "
                        "No prose, no markdown fences."
                    ),
                }
            )
            try:
                content, usage2 = self._chat(messages, 0.0)
                total_usage = LLMUsage(
                    model=usage.model,
                    prompt_tokens=usage.prompt_tokens + usage2.prompt_tokens,
                    completion_tokens=usage.completion_tokens + usage2.completion_tokens,
                    total_tokens=usage.total_tokens + usage2.total_tokens,
                )
                parsed = schema.model_validate(_extract_json(content))
            except (LLMError, json.JSONDecodeError, ValidationError):
                # Graceful degradation: empty findings, never a crash.
                parsed = schema()

        if self.cache_enabled:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            key = self._cache_key(system, user)
            key.write_text(
                json.dumps({"parsed": parsed.model_dump()}, default=str), encoding="utf-8"
            )
        return parsed, total_usage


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
    ) -> None:
        self.responses = list(responses or [])
        self.selector = selector
        self.calls: list[dict] = []
        self.model = "fake-model"
        self._lock = threading.Lock()

    def structured(
        self, *, system: str, user: str, schema: type[T], temperature: float | None = None
    ) -> tuple[T, LLMUsage]:
        item: str | dict | Exception
        with self._lock:
            call = {"system": system, "user": user, "temperature": temperature}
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
            model=self.model, prompt_tokens=100, completion_tokens=50, total_tokens=150
        )
        return parsed, usage

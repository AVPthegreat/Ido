"""TR-005 model routing per agent."""

from __future__ import annotations

import pytest

from ido.core.config import get_settings
from ido.core.errors import ConfigurationError
from ido.llm.client import FakeLLM, LiteLLMClient
from ido.llm.router import SPECIALIST_AGENT, ModelRouter, build_router, model_for_role


class TestDefaults:
    def test_trd_table(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("IDO_LLM_MODEL", raising=False)
        get_settings.cache_clear()
        assert model_for_role("security") == "anthropic/claude-sonnet-5-5"
        assert model_for_role("logic") == "anthropic/claude-haiku-5-5"
        assert model_for_role("quality") == "anthropic/claude-haiku-5-5"
        assert model_for_role("triage") == "anthropic/claude-haiku-5-5"
        assert model_for_role("verifier") == "anthropic/claude-sonnet-5-5"
        assert model_for_role("judge") == "anthropic/claude-haiku-5-5"
        assert model_for_role("reviewer") == "anthropic/claude-sonnet-5-5"

    def test_env_override_and_empty_falls_back(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("IDO_LLM_MODEL", "openai/gpt-4o-mini")
        monkeypatch.setenv("IDO_LLM_MODEL_SECURITY", "anthropic/claude-opus-5-5")
        monkeypatch.setenv("IDO_LLM_MODEL_LOGIC", "")
        get_settings.cache_clear()
        assert model_for_role("security") == "anthropic/claude-opus-5-5"
        assert model_for_role("logic") == "openai/gpt-4o-mini"

    def test_every_specialist_maps_to_a_trd_agent(self) -> None:
        assert set(SPECIALIST_AGENT.values()) == {"security", "logic", "quality"}
        assert SPECIALIST_AGENT["security"] == "security"
        assert SPECIALIST_AGENT["correctness"] == "logic"
        assert SPECIALIST_AGENT["style"] == "quality"


class TestBuildRouter:
    def test_missing_key_fails_fast(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("IDO_LLM_API_KEY", "")
        monkeypatch.setenv("IDO_LLM_BASE_URL", "")
        get_settings.cache_clear()
        with pytest.raises(ConfigurationError, match="IDO_LLM_API_KEY"):
            build_router()

    def test_routes_specialists_to_agent_models(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("IDO_LLM_API_KEY", "k")
        monkeypatch.delenv("IDO_LLM_MODEL", raising=False)
        get_settings.cache_clear()
        router = build_router()
        sec = router.for_specialist("security")
        logic = router.for_specialist("concurrency")
        assert isinstance(sec, LiteLLMClient) and sec.model.endswith("claude-sonnet-5-5")
        assert isinstance(logic, LiteLLMClient) and logic.model.endswith("claude-haiku-5-5")
        assert sec.reasoning_effort == "medium" and logic.reasoning_effort == "low"
        # same (model, effort) pair -> one shared client
        assert router.for_role("logic") is router.for_role("quality")
        assert router.table()["verifier"] == "anthropic/claude-sonnet-5-5"


def test_single_router_uses_one_client() -> None:
    fake = FakeLLM([])
    judge = FakeLLM([])
    router = ModelRouter.single(fake, judge=judge)
    assert router.for_specialist("security") is fake
    assert router.for_role("judge") is judge

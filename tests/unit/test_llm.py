"""LLM layer: schema validation, JSON extraction, client behaviors, prompt loading."""

from __future__ import annotations

import json

import httpx
import pytest
from pydantic import ValidationError

from ido.llm.client import FakeLLM, OpenAICompatibleClient, _extract_json
from ido.llm.prompts import load_prompt
from ido.llm.schema import FindingDraft, ReviewerOutput


def _ok_payload() -> dict:
    return {
        "findings": [
            {
                "file_path": "src/a.py",
                "line_start": 3,
                "line_end": 4,
                "category": "correctness",
                "severity": "high",
                "title": "Off-by-one",
                "description": "Loop runs one extra time.",
                "evidence": ["for i in range(0, n + 1):"],
                "suggested_fix": "Use range(0, n).",
                "confidence": 0.9,
            }
        ],
        "injection_flag": False,
        "summary": "One issue.",
    }


class TestSchema:
    def test_valid_draft_parses(self) -> None:
        out = ReviewerOutput.model_validate(_ok_payload())
        assert out.findings[0].category.value == "correctness"
        assert out.findings[0].confidence == 0.9

    def test_bad_category_rejected(self) -> None:
        payload = _ok_payload()
        payload["findings"][0]["category"] = "vibes"
        with pytest.raises(ValidationError):
            ReviewerOutput.model_validate(payload)

    def test_line_order_enforced(self) -> None:
        payload = _ok_payload()
        payload["findings"][0].update(line_start=10, line_end=5)
        with pytest.raises(ValidationError):
            ReviewerOutput.model_validate(payload)

    def test_confidence_bounds(self) -> None:
        payload = _ok_payload()
        payload["findings"][0]["confidence"] = 1.5
        with pytest.raises(ValidationError):
            ReviewerOutput.model_validate(payload)


class TestExtractJson:
    def test_plain(self) -> None:
        assert _extract_json('{"a": 1}') == {"a": 1}

    def test_fenced(self) -> None:
        assert _extract_json('```json\n{"a": 1}\n```') == {"a": 1}

    def test_prose_wrapped(self) -> None:
        assert _extract_json('Here you go: {"a": 1} hope it helps') == {"a": 1}


class TestPromptLoading:
    def test_reviewer_prompt_has_version(self) -> None:
        text, version = load_prompt("reviewer")
        assert version == "v1"
        assert "PROMPT_VERSION" not in text
        assert "untrusted_source" in text
        assert "Output contract" in text

    def test_load_is_cached(self) -> None:
        assert load_prompt("reviewer") is load_prompt("reviewer")


def _mock_transport(responses: list[httpx.Response]) -> httpx.MockTransport:
    calls = iter(responses)

    def handler(request: httpx.Request) -> httpx.Response:
        try:
            return next(calls)
        except StopIteration:
            raise AssertionError("unexpected extra LLM call") from None

    return httpx.MockTransport(handler)


def _completion(content: str, status: int = 200) -> httpx.Response:
    return httpx.Response(
        status,
        json={
            "model": "test-model",
            "choices": [{"message": {"content": content}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        },
    )


@pytest.fixture
def llm_client() -> OpenAICompatibleClient:
    return OpenAICompatibleClient(api_key="k", base_url="https://fake.local/v1", model="m")


class TestOpenAICompatibleClient:
    def test_happy_path(self, llm_client: OpenAICompatibleClient, monkeypatch) -> None:
        llm_client._http = httpx.Client(
            transport=_mock_transport([_completion(json.dumps(_ok_payload()))])
        )
        parsed, usage = llm_client.structured(system="s", user="u", schema=ReviewerOutput)
        assert len(parsed.findings) == 1
        assert usage.total_tokens == 15

    def test_repair_reask_recovers(self, llm_client: OpenAICompatibleClient, monkeypatch) -> None:
        monkeypatch.setattr("time.sleep", lambda *_: None)
        bad = _completion('{"findings": [{"category": "nope"}]}')
        good = _completion(json.dumps(_ok_payload()))
        llm_client._http = httpx.Client(transport=_mock_transport([bad, good]))
        parsed, _ = llm_client.structured(system="s", user="u", schema=ReviewerOutput)
        assert len(parsed.findings) == 1

    def test_double_failure_degrades_to_empty(self, llm_client, monkeypatch) -> None:
        monkeypatch.setattr("time.sleep", lambda *_: None)
        bad1 = _completion("garbage not json")
        bad2 = _completion("still not json")
        llm_client._http = httpx.Client(transport=_mock_transport([bad1, bad2]))
        parsed, _ = llm_client.structured(system="s", user="u", schema=ReviewerOutput)
        assert parsed.findings == []  # graceful, not a crash

    def test_429_then_success(self, llm_client, monkeypatch) -> None:
        monkeypatch.setattr("time.sleep", lambda *_: None)
        throttled = httpx.Response(429, json={"error": "rate limited"})
        llm_client._http = httpx.Client(
            transport=_mock_transport([throttled, _completion(json.dumps(_ok_payload()))])
        )
        parsed, _ = llm_client.structured(system="s", user="u", schema=ReviewerOutput)
        assert len(parsed.findings) == 1

    def test_disk_cache_roundtrip(self, llm_client, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        llm_client.cache_enabled = True
        llm_client._http = httpx.Client(
            transport=_mock_transport([_completion(json.dumps(_ok_payload()))])
        )
        parsed1, usage1 = llm_client.structured(system="s", user="u", schema=ReviewerOutput)
        parsed2, usage2 = llm_client.structured(system="s", user="u", schema=ReviewerOutput)
        assert usage1.cached is False
        assert usage2.cached is True
        assert parsed1 == parsed2


class TestFakeLLM:
    def test_scripts_and_records(self) -> None:
        fake = FakeLLM([_ok_payload()])
        parsed, usage = fake.structured(system="s", user="u", schema=ReviewerOutput)
        assert parsed.findings[0].title == "Off-by-one"
        assert len(fake.calls) == 1
        assert usage.model == "fake-model"

    def test_raises_when_exhausted(self) -> None:
        fake = FakeLLM([])
        with pytest.raises(AssertionError):
            fake.structured(system="s", user="u", schema=ReviewerOutput)


class TestFindingDraftDirect:
    def test_minimal_draft(self) -> None:
        d = FindingDraft(
            file_path="a.py",
            line_start=1,
            line_end=1,
            category="security",
            severity="critical",
            title="SQL injection",
            description="String-formatted SQL.",
            confidence=0.8,
        )
        assert d.evidence == []

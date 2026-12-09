"""LLM layer: schema validation, JSON extraction, client behaviors, prompt loading."""

from __future__ import annotations

import json

import pytest
from pydantic import ValidationError

from ido.llm.client import FakeLLM, LiteLLMClient, _extract_json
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
        assert version == "v2"  # v2: static-analysis evidence section
        assert "PROMPT_VERSION" not in text
        assert "untrusted_source" in text
        assert "Output contract" in text

    def test_load_is_cached(self) -> None:
        assert load_prompt("reviewer") is load_prompt("reviewer")


MODEL = "anthropic/claude-haiku-5-5"


def _scripted(*items):
    """A completion() stand-in: real litellm.completion with mock_response.

    Exercises LiteLLM's own response/usage objects without any network call.
    Exceptions in `items` are raised instead (provider errors).
    """
    import litellm

    queue = list(items)
    calls: list[dict] = []

    def completion(**kwargs):
        calls.append(kwargs)
        if not queue:
            raise AssertionError("unexpected extra LLM call")
        item = queue.pop(0)
        if isinstance(item, BaseException):
            raise item
        return litellm.completion(**{**kwargs, "mock_response": item})

    completion.calls = calls  # type: ignore[attr-defined]
    return completion


def _client(completion, **kw) -> LiteLLMClient:
    return LiteLLMClient(
        model=kw.pop("model", MODEL),
        api_key="k",
        completion=completion,
        sleep=lambda _s: None,
        **kw,
    )


def _rate_limited():
    import litellm

    return litellm.RateLimitError(message="slow down", llm_provider="anthropic", model=MODEL)


class TestLiteLLMClient:
    def test_happy_path(self) -> None:
        completion = _scripted(json.dumps(_ok_payload()))
        parsed, usage = _client(completion).structured(system="s", user="u", schema=ReviewerOutput)
        assert len(parsed.findings) == 1
        assert usage.total_tokens == usage.prompt_tokens + usage.completion_tokens > 0
        assert usage.model == MODEL
        assert usage.calls == 1

    def test_repair_reask_recovers(self) -> None:
        bad = '{"findings": [{"category": "nope"}]}'
        completion = _scripted(bad, json.dumps(_ok_payload()))
        parsed, usage = _client(completion).structured(system="s", user="u", schema=ReviewerOutput)
        assert len(parsed.findings) == 1
        assert usage.repaired is True and usage.calls == 2
        # the re-ask shows the model its own answer and the contract violation
        second = completion.calls[1]["messages"]
        assert (
            second[-2]["role"] == "assistant"
            and "violated the output contract" in second[-1]["content"]
        )

    def test_double_failure_degrades_to_empty(self) -> None:
        completion = _scripted("garbage not json", "still not json")
        parsed, usage = _client(completion).structured(system="s", user="u", schema=ReviewerOutput)
        assert parsed.findings == []  # graceful, not a crash
        assert usage.degraded is True

    def test_429_then_success(self) -> None:
        completion = _scripted(_rate_limited(), json.dumps(_ok_payload()))
        parsed, _ = _client(completion).structured(system="s", user="u", schema=ReviewerOutput)
        assert len(parsed.findings) == 1
        assert len(completion.calls) == 2

    def test_disk_cache_roundtrip(self, tmp_path, monkeypatch) -> None:
        monkeypatch.chdir(tmp_path)
        completion = _scripted(json.dumps(_ok_payload()))
        client = _client(completion, cache=True)
        parsed1, usage1 = client.structured(system="s", user="u", schema=ReviewerOutput)
        parsed2, usage2 = client.structured(system="s", user="u", schema=ReviewerOutput)
        assert usage1.cached is False and usage1.cost_usd > 0
        assert usage2.cached is True and usage2.cost_usd == 0.0  # cache hits are free
        assert parsed1 == parsed2
        assert len(completion.calls) == 1


class TestLiteLLMClientBehaviour:
    def test_cost_from_litellm_price_map(self) -> None:
        from ido.llm.pricing import rate_for

        completion = _scripted(json.dumps(_ok_payload()))
        _, usage = _client(completion).structured(system="s", user="u", schema=ReviewerOutput)
        rate = rate_for(MODEL)
        assert rate.source == "litellm"
        expected = usage.prompt_tokens * rate.input_per_token + (
            usage.completion_tokens * rate.output_per_token
        )
        assert usage.cost_usd == pytest.approx(expected)

    def test_price_override_wins(self, monkeypatch) -> None:
        from ido.core.config import get_settings
        from ido.llm.pricing import cost_usd

        monkeypatch.setenv(
            "IDO_LLM_PRICE_OVERRIDES", json.dumps({MODEL: {"input": 1.0, "output": 2.0}})
        )
        get_settings.cache_clear()
        assert cost_usd(MODEL, 1_000_000, 1_000_000) == pytest.approx(3.0)

    def test_unknown_model_charged_conservatively(self) -> None:
        from ido.llm.pricing import rate_for

        rate = rate_for("someprovider/not-a-real-model")
        assert rate.source == "fallback"
        assert rate.input_per_token * 1_000_000 >= 10.0

    def test_no_sampling_params_for_models_that_reject_them(self) -> None:
        completion = _scripted(json.dumps(_ok_payload()))
        _client(completion, reasoning_effort="low").structured(
            system="s", user="u", schema=ReviewerOutput
        )
        sent = completion.calls[0]
        assert "temperature" not in sent  # Claude 5.x: non-default sampling is a 400
        assert sent["reasoning_effort"] == "low"
        assert sent["timeout"] > 0 and sent["max_tokens"] > 0

    def test_auth_error_fails_fast_without_retry(self) -> None:
        import litellm

        from ido.llm.client import LLMError

        err = litellm.AuthenticationError(message="bad key", llm_provider="anthropic", model=MODEL)
        completion = _scripted(err)
        with pytest.raises(LLMError, match="AuthenticationError"):
            _client(completion).structured(system="s", user="u", schema=ReviewerOutput)
        assert len(completion.calls) == 1

    def test_retries_exhausted_then_fallback_model(self) -> None:
        completion = _scripted(_rate_limited(), _rate_limited(), json.dumps(_ok_payload()))
        client = _client(completion, max_retries=1, fallback_model="anthropic/claude-sonnet-5-5")
        parsed, usage = client.structured(system="s", user="u", schema=ReviewerOutput)
        assert len(parsed.findings) == 1
        assert [c["model"] for c in completion.calls] == [
            MODEL,
            MODEL,
            "anthropic/claude-sonnet-5-5",
        ]
        assert usage.model == "anthropic/claude-sonnet-5-5"

    def test_backoff_is_exponential(self) -> None:
        delays: list[float] = []
        completion = _scripted(_rate_limited(), _rate_limited(), json.dumps(_ok_payload()))
        client = LiteLLMClient(
            model=MODEL, api_key="k", completion=completion, sleep=delays.append, max_retries=2
        )
        client.structured(system="s", user="u", schema=ReviewerOutput)
        assert len(delays) == 2
        assert 1.0 <= delays[0] <= 1.5 and 2.0 <= delays[1] <= 3.0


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


class TestOversizedAnswersKeepTheirFindings:
    """Red team (docs/BREAK_REPORT.md): one over-long field used to invalidate the
    whole reply; after one re-ask the review silently became EMPTY. A PR could
    prompt-inject "write a 5,000-character description" to erase every finding."""

    def _two_findings(self, **over) -> dict:
        payload = _ok_payload()
        second = dict(payload["findings"][0], title="Second finding", line_start=9, line_end=9)
        payload["findings"].append(second)
        payload["findings"][0].update(over)
        return payload

    def test_too_long_text_is_trimmed_without_a_second_call(self) -> None:
        payload = self._two_findings(description="x" * 100_000, suggested_fix="y" * 50_000)
        payload["summary"] = "s" * 10_000
        completion = _scripted(json.dumps(payload))
        parsed, usage = _client(completion).structured(system="s", user="u", schema=ReviewerOutput)
        assert [f.title for f in parsed.findings] == ["Off-by-one", "Second finding"]
        assert len(parsed.findings[0].description) <= 2000
        assert parsed.findings[0].description.endswith("…")
        assert len(completion.calls) == 1  # no paid re-ask for a length problem
        assert usage.repaired is True and usage.degraded is False

    def test_too_many_findings_and_evidence_items_are_capped(self) -> None:
        payload = _ok_payload()
        payload["findings"] = [
            dict(payload["findings"][0], line_start=i, line_end=i) for i in range(1, 41)
        ]
        payload["findings"][0]["evidence"] = ["e"] * 50
        completion = _scripted(json.dumps(payload), json.dumps(payload))
        parsed, usage = _client(completion).structured(system="s", user="u", schema=ReviewerOutput)
        assert len(parsed.findings) == 32  # the contract's cap, not zero
        assert len(parsed.findings[0].evidence) <= 6
        assert usage.degraded is False

    def test_one_broken_finding_does_not_erase_the_others(self) -> None:
        payload = self._two_findings(category="not-a-category")
        completion = _scripted(json.dumps(payload), json.dumps(payload))  # re-ask repeats it
        parsed, usage = _client(completion).structured(system="s", user="u", schema=ReviewerOutput)
        assert [f.title for f in parsed.findings] == ["Second finding"]
        assert len(completion.calls) == 2  # re-asked first: it might have fixed the item
        assert usage.degraded is False

    def test_garbage_still_degrades_to_empty(self) -> None:
        completion = _scripted('{"findings": "nope"}', "[]")
        parsed, usage = _client(completion).structured(system="s", user="u", schema=ReviewerOutput)
        assert parsed.findings == [] and usage.degraded is True


class TestCodeIsNeverCut:
    """Review of PR #47: salvage() cut every over-long string, code included. A cut
    patch is a corrupt diff; a cut suggested fix is broken code in a suggestion."""

    def test_overlong_suggested_fix_is_dropped_not_cut(self) -> None:
        payload = _ok_payload()
        payload["findings"][0]["suggested_fix"] = "fix_line()\n" * 400  # > 2,000 chars
        payload["findings"][0]["description"] = "d" * 5000
        completion = _scripted(json.dumps(payload))
        parsed, usage = _client(completion).structured(system="s", user="u", schema=ReviewerOutput)
        (f,) = parsed.findings
        assert f.suggested_fix == ""  # dropped whole, never half a fix
        assert f.description.endswith("…")  # prose is still trimmed
        assert f.evidence == ["for i in range(0, n + 1):"]
        assert len(completion.calls) == 1 and usage.dropped_items == 0

    def test_evidence_keeps_whole_quotes_only(self) -> None:
        payload = _ok_payload()
        quotes = [f"line_{i} = compute({i})" for i in range(9)]
        payload["findings"][0]["evidence"] = quotes
        completion = _scripted(json.dumps(payload))
        parsed, _ = _client(completion).structured(system="s", user="u", schema=ReviewerOutput)
        kept = parsed.findings[0].evidence
        assert kept and all(q in quotes for q in kept)

    def test_a_cut_patch_never_reaches_git_apply(self, monkeypatch) -> None:
        from ido.fixes import worker
        from ido.llm.schema import PatchOutput

        body = "".join(f"-old_{i}\n+new_{i}\n" for i in range(2000))
        patch = "--- a/src/a.py\n+++ b/src/a.py\n@@ -1,2000 +1,2000 @@\n" + body
        assert len(patch) > 20000
        payload = {"patch": patch}
        assert PatchOutput.model_fields["patch"].metadata  # the limit is real

        def no_git(*a, **k):
            raise AssertionError("a cut patch reached git apply")

        monkeypatch.setattr(worker, "_git_apply", no_git)
        monkeypatch.setattr(worker, "validate_patch", no_git)
        target = worker.FixTarget(
            external_key="F-1",
            severity="high",
            category="correctness",
            title="t",
            description="d",
            suggested_fix="",
            file_path="src/a.py",
            line_start=1,
            line_end=1,
        )
        completion = _scripted(json.dumps(payload))
        proposal = worker.propose_patch(
            _client(completion), target=target, original="old\n", max_lines=50
        )
        assert proposal.patch == ""  # the documented "no safe fix" answer
        assert proposal.checks == []

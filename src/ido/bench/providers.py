"""LLM providers for the benchmark: recording wrapper, the fake, the real one.

RecordingLLM wraps any LLMClient and records every call: which pipeline stage
made it (triage / reviewer / specialist:<role> / verifier / judge), tokens,
latency and the drafts a reviewer or specialist returned. The runner uses the
record for cost per review and for the per-agent breakdown, without touching
the pipeline code.

BenchFakeLLM is the offline provider (`--llm fake`). It is NOT a model and
NOT an oracle: it never sees the ground truth. Every reviewer/specialist
answer is the built-in static signal scanner run over the diff in its own
prompt, routed to the matching specialist; verifier says CONFIRMED to all;
judge posts all. Its numbers therefore measure the plumbing (and roughly
equal the static-only baseline), never Ido's review quality. Token counts
are estimated from prompt length (chars/4), which makes a fake run a usable
token/cost forecast for the real run.
"""

from __future__ import annotations

import json
import re
import threading
import time
from dataclasses import dataclass, field
from typing import Any, TypeVar

from pydantic import BaseModel

from ido.llm.schema import (
    JudgeOutput,
    LLMUsage,
    ReviewerOutput,
    TriageOutput,
    VerifierOutput,
)
from ido.review.diffmodel import parse_patch
from ido.verify.static import SIGNALS

T = TypeVar("T", bound=BaseModel)

_CHARS_PER_TOKEN = 4

# built-in signal -> (category, severity, specialist role, title)
SIGNAL_FINDINGS: dict[str, tuple[str, str, str, str]] = {
    "sql-concat": ("security", "critical", "security", "SQL built by string concatenation"),
    "hardcoded-secret": ("security", "critical", "security", "Hardcoded credential"),
    "shell-true": ("security", "high", "security", "Shell command with shell=True"),
    "eval-exec": ("security", "high", "security", "eval/exec on dynamic input"),
    "except-pass": ("correctness", "medium", "correctness", "Exception silently swallowed"),
    "mutable-default": ("correctness", "medium", "correctness", "Mutable default argument"),
    "assert-guard": ("security", "high", "security", "Authorization enforced with assert"),
    "yaml-unsafe-load": ("security", "high", "security", "yaml.load without a safe Loader"),
}


def stage_of(system: str, schema: type) -> str:
    """Which pipeline stage made this call (from the schema + system prompt)."""
    if schema is TriageOutput:
        return "triage"
    if schema is VerifierOutput:
        return "verifier"
    if schema is JudgeOutput:
        return "judge"
    if schema is ReviewerOutput:
        from ido.review.specialists import ROLES, _render_system

        for role in ROLES:
            if system.startswith(_render_system(role)[0]):
                return f"specialist:{role}"
        return "reviewer"
    return schema.__name__.lower()


@dataclass
class CallRecord:
    stage: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float
    drafts: list[dict] = field(default_factory=list)
    error: str = ""


class RecordingLLM:
    """Records every call. With `root`, records go to the root recorder, so a
    per-agent router (one client per role, TR-005) still yields one record
    list per case."""

    def __init__(self, inner: Any, *, root: RecordingLLM | None = None) -> None:
        self.inner = inner
        self.model = getattr(inner, "model", "unknown")
        self._root = root
        self.records: list[CallRecord] = []
        self._lock = threading.Lock()

    def _sink(self) -> RecordingLLM:
        return self._root if self._root is not None else self

    def reset(self) -> list[CallRecord]:
        sink = self._sink()
        with sink._lock:
            out, sink.records = sink.records, []
        return out

    def structured(
        self, *, system: str, user: str, schema: type[T], temperature: float | None = None
    ) -> tuple[T, LLMUsage]:
        stage = stage_of(system, schema)
        start = time.perf_counter()
        try:
            output, usage = self.inner.structured(
                system=system, user=user, schema=schema, temperature=temperature
            )
        except Exception as exc:
            sink = self._sink()
            with sink._lock:
                sink.records.append(
                    CallRecord(stage, self.model, 0, 0, _ms(start), error=type(exc).__name__)
                )
            raise
        drafts = (
            [f.model_dump(mode="json") for f in output.findings]
            if isinstance(output, ReviewerOutput)
            else []
        )
        sink = self._sink()
        with sink._lock:
            sink.records.append(
                CallRecord(
                    stage,
                    usage.model or self.model,
                    usage.prompt_tokens,
                    usage.completion_tokens,
                    _ms(start),
                    drafts,
                )
            )
        return output, usage


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


_DIFF_BLOCK = re.compile(r'<untrusted_source name="diff">\n(.*?)\n</untrusted_source>', re.S)
_FILE_SPLIT = re.compile(r"^diff --git a/(.+?) b/(.+?)$", re.M)


def diff_files_from_prompt(user: str) -> list[tuple[str, str]]:
    """(path, patch) pairs from the rendered diff block of a review prompt."""
    m = _DIFF_BLOCK.search(user)
    if not m:
        return []
    text = m.group(1)
    heads = list(_FILE_SPLIT.finditer(text))
    out = []
    for i, h in enumerate(heads):
        end = heads[i + 1].start() if i + 1 < len(heads) else len(text)
        out.append((h.group(2), text[h.end() + 1 : end]))
    return out


class BenchFakeLLM:
    model = "fake-static-echo"

    def _review(self, system: str, user: str) -> dict:
        stage = stage_of(system, ReviewerOutput)
        role = stage.split(":", 1)[1] if stage.startswith("specialist:") else None
        findings = []
        for path, patch in diff_files_from_prompt(user):
            fd = parse_patch(patch, new_path=path)
            for line_no, text in fd.changed_texts:
                for name, pattern in SIGNALS:
                    if not pattern.search(text):
                        continue
                    category, severity, owner, title = SIGNAL_FINDINGS[name]
                    if role is not None and owner != role:
                        continue
                    findings.append(
                        {
                            "file_path": path,
                            "line_start": line_no,
                            "line_end": line_no,
                            "category": category,
                            "severity": severity,
                            "title": title,
                            "description": f"Static signal `{name}` matched this added line.",
                            "evidence": [text[:200]],
                            "suggested_fix": "",
                            "confidence": 0.8,
                        }
                    )
        return {"findings": findings[:32], "summary": "fake provider (static echo)"}

    def structured(
        self, *, system: str, user: str, schema: type[T], temperature: float | None = None
    ) -> tuple[T, LLMUsage]:
        payload: dict
        if schema is TriageOutput:
            payload = {"pr_type": "code", "run_specialists": ["security", "correctness"]}
        elif schema is VerifierOutput:
            section = user.split("FINDINGS TO VERIFY:", 1)[-1]
            count = len(re.findall(r"^### \d+\. ", section, re.M))
            payload = {
                "verdicts": [
                    {"index": i, "verdict": "CONFIRMED", "justification": "fake"}
                    for i in range(1, min(count, 32) + 1)
                ]
            }
        elif schema is JudgeOutput:
            section = user.split("VERIFIED FINDINGS:", 1)[-1]
            keys = re.findall(r"^- (F-[A-Za-z0-9]+) \(", section, re.M)
            payload = {"summary": "fake", "decisions": [{"external_key": k} for k in keys[:32]]}
        elif schema is ReviewerOutput:
            payload = self._review(system, user)
        else:
            payload = {}
        parsed = schema.model_validate(payload)
        prompt_tokens = (len(system) + len(user)) // _CHARS_PER_TOKEN
        completion_tokens = max(1, len(json.dumps(payload)) // _CHARS_PER_TOKEN)
        return parsed, LLMUsage(
            model=self.model,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
        )


def make_real_router() -> Any:
    """The configured providers, one model per agent (TR-005), exactly as the
    worker builds them (`build_router`), with the disk cache off so every case
    is a fresh call. Needs IDO_LLM_API_KEY (or IDO_LLM_BASE_URL)."""
    from ido.llm.router import build_router

    return build_router(cache=False)


def recording_router(router: Any) -> tuple[RecordingLLM, Any]:
    """Wrap every role's client of a ModelRouter; all records go to one root."""
    root = RecordingLLM(router.default)
    return root, router.map_clients(lambda _role, client: RecordingLLM(client, root=root))

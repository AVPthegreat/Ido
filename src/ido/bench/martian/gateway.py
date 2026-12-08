"""A local OpenAI-compatible endpoint that Martian's unmodified scripts talk to.

Martian's steps 2, 2.5 and 3 call `AsyncOpenAI(base_url=MARTIAN_BASE_URL)`.
The harness points MARTIAN_BASE_URL at this gateway (127.0.0.1, random port,
random bearer secret) and picks a backend:

  FakeJudgeBackend     dry run. No network, no model: extraction splits the
                       review into its comments, dedup returns singletons, and
                       the judge matches on word overlap. A plumbing check that
                       proves Martian's own code ran end to end; never a score.
  ForwardBackend       real run. Forwards each request to the real provider
                       (rewriting the model id if asked) and meters spend with
                       a HARD cap: a request is admitted only if the spend so
                       far, plus what in-flight requests may cost, plus this
                       request's worst case, stays within the cap. Refused
                       requests get HTTP 402 and the gateway trips, so the
                       orchestrator stops the step at once.

The real API key lives only in this process (read from the environment by the
caller); Martian's scripts get the random local secret.
"""

from __future__ import annotations

import json
import re
import secrets
import threading
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Protocol

import httpx

CHARS_PER_TOKEN = 4
PROMPT_SAFETY = 1.3  # tokenizer variance on the admission estimate
COMPLETION_RESERVE_TOKENS = 2048  # worst-case answer reserved per admitted request

_WORD = re.compile(r"[a-z_][a-z0-9_]{2,}")
_STOP = frozenset(
    re.findall(
        r"\w+",
        "the and for this that with from are was were has have not but can will should could "
        "into when then than which while where what also only does there their they them",
    )
)


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // CHARS_PER_TOKEN)


def classify(user: str) -> str:
    """Which Martian step a prompt belongs to (from their prompt templates)."""
    if "Golden Comment (the issue we're looking for):" in user:
        return "judge"
    if "You are identifying duplicate code review comments." in user:
        return "dedup"
    if "Code Review Comment:" in user:
        return "extract"
    return "other"


@dataclass
class StepUsage:
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0


@dataclass
class SpendMeter:
    """Hard cap with reservations, thread-safe."""

    cap_usd: float
    input_usd_per_mtok: float
    output_usd_per_mtok: float
    spent_usd: float = 0.0
    reserved_usd: float = 0.0
    refused: int = 0
    tripped: bool = False
    by_step: dict[str, StepUsage] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def cost(self, prompt_tokens: int, completion_tokens: int) -> float:
        return (
            prompt_tokens * self.input_usd_per_mtok + completion_tokens * self.output_usd_per_mtok
        ) / 1_000_000

    def worst_case(self, prompt_text: str) -> float:
        return self.cost(
            int(estimate_tokens(prompt_text) * PROMPT_SAFETY), COMPLETION_RESERVE_TOKENS
        )

    def admit(self, reserve_usd: float) -> bool:
        with self._lock:
            if self.tripped or self.spent_usd + self.reserved_usd + reserve_usd > self.cap_usd:
                self.refused += 1
                self.tripped = True
                return False
            self.reserved_usd += reserve_usd
            return True

    def settle(
        self,
        reserve_usd: float,
        step: str,
        prompt_tokens: int,
        completion_tokens: int,
        cost_usd: float,
    ) -> None:
        with self._lock:
            self.reserved_usd = max(0.0, self.reserved_usd - reserve_usd)
            self.spent_usd += cost_usd
            row = self.by_step.setdefault(step, StepUsage())
            row.calls += 1
            row.prompt_tokens += prompt_tokens
            row.completion_tokens += completion_tokens
            row.cost_usd += cost_usd

    def release(self, reserve_usd: float) -> None:
        with self._lock:
            self.reserved_usd = max(0.0, self.reserved_usd - reserve_usd)

    def summary(self) -> dict:
        with self._lock:
            return {
                "cap_usd": self.cap_usd,
                "spent_usd": round(self.spent_usd, 6),
                "refused_requests": self.refused,
                "cap_reached": self.tripped,
                "by_step": {k: vars(v).copy() for k, v in sorted(self.by_step.items())},
            }


class Backend(Protocol):
    def complete(self, body: dict) -> tuple[int, dict]: ...


def _user_text(body: dict) -> str:
    return "\n".join(
        str(m.get("content", "")) for m in body.get("messages", []) if m.get("role") == "user"
    )


def _all_text(body: dict) -> str:
    return "\n".join(str(m.get("content", "")) for m in body.get("messages", []))


def _words(text: str) -> set[str]:
    return {w for w in _WORD.findall(text.lower()) if w not in _STOP}


def _between(text: str, start: str, end: str) -> str:
    head = text.split(start, 1)[-1]
    return head.split(end, 1)[0]


class FakeJudgeBackend:
    """Deterministic, offline stand-in for the judge model (dry run only)."""

    model = "ido-fake-judge"
    match_threshold = 0.2

    def __init__(self, meter: SpendMeter) -> None:
        self.meter = meter

    def answer(self, user: str) -> dict:
        step = classify(user)
        if step == "extract":
            comment = _between(user, "Code Review Comment:\n", "\n\nInstructions:")
            issues = []
            for chunk in comment.split("\n\n---\n\n"):
                lines = [ln.strip(" *#>`-") for ln in chunk.strip().splitlines() if ln.strip()]
                if lines and len(" ".join(lines)) >= 20:
                    issues.append(" ".join(lines[:3])[:400])
            return {"issues": issues}
        if step == "dedup":
            section = _between(user, "Candidates:\n", "\n\nReturn ONLY a JSON object")
            n = 0
            for m in re.finditer(r"^(\d+)\. ", section, re.M):
                if int(m.group(1)) == n:
                    n += 1
            return {"groups": [[i] for i in range(n)]}
        if step == "judge":
            golden = _between(
                user, "Golden Comment (the issue we're looking for):\n", "\n\nCandidate Issue"
            )
            cand = _between(
                user, "Candidate Issue (from the tool's review):\n", "\n\nInstructions:"
            )
            a, b = _words(golden), _words(cand)
            overlap = len(a & b) / len(a | b) if a | b else 0.0
            return {
                "reasoning": f"fake judge: word overlap {overlap:.2f}",
                "match": overlap >= self.match_threshold,
                "confidence": round(overlap, 2),
            }
        return {}

    def complete(self, body: dict) -> tuple[int, dict]:
        user = _user_text(body)
        payload = self.answer(user)
        content = json.dumps(payload)
        prompt_tokens = estimate_tokens(_all_text(body))
        completion_tokens = estimate_tokens(content)
        self.meter.settle(0.0, classify(user), prompt_tokens, completion_tokens, 0.0)
        return 200, _completion(self.model, content, prompt_tokens, completion_tokens)


class ForwardBackend:
    """Forwards to an OpenAI-compatible provider under the meter's hard cap."""

    def __init__(
        self,
        meter: SpendMeter,
        *,
        base_url: str,
        api_key: str,
        upstream_model: str | None = None,
        timeout: float = 60.0,
        client: httpx.Client | None = None,
    ) -> None:
        self.meter = meter
        self.url = base_url.rstrip("/") + "/chat/completions"
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self.upstream_model = upstream_model
        self._client = client or httpx.Client(timeout=timeout)

    def complete(self, body: dict) -> tuple[int, dict]:
        user = _user_text(body)
        step = classify(user)
        reserve = self.meter.worst_case(_all_text(body))
        if not self.meter.admit(reserve):
            return 402, {
                "error": {
                    "message": f"ido spend cap ${self.meter.cap_usd:.2f} reached; request refused",
                    "type": "spend_cap",
                }
            }
        forwarded = dict(body)
        if self.upstream_model:
            forwarded["model"] = self.upstream_model
        try:
            resp = self._client.post(self.url, json=forwarded, headers=self._headers)
        except httpx.HTTPError as exc:
            self.meter.release(reserve)
            return 502, {"error": {"message": f"upstream error: {type(exc).__name__}"}}
        try:
            data = resp.json()
        except ValueError:
            data = {"error": {"message": f"upstream returned non-JSON ({resp.status_code})"}}
        usage = data.get("usage") if isinstance(data, dict) else None
        if resp.status_code == 200 and isinstance(usage, dict):
            pt = int(usage.get("prompt_tokens") or 0)
            ct = int(usage.get("completion_tokens") or 0)
            self.meter.settle(reserve, step, pt, ct, self.meter.cost(pt, ct))
        elif resp.status_code == 200:
            # no usage reported: charge the reservation (never undercount)
            self.meter.settle(reserve, step, 0, 0, reserve)
        else:
            self.meter.release(reserve)  # provider errors are not billed
        return resp.status_code, data


def _completion(model: str, content: str, prompt_tokens: int, completion_tokens: int) -> dict:
    return {
        "id": "chatcmpl-ido-" + secrets.token_hex(6),
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


class Gateway:
    """`with Gateway(backend) as gw:` -> gw.base_url, gw.secret."""

    def __init__(self, backend: Backend) -> None:
        self.backend = backend
        self.secret = "ido-local-" + secrets.token_hex(16)
        self._server: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None

    @property
    def base_url(self) -> str:
        assert self._server is not None, "gateway not started"
        host, port = self._server.server_address[:2]
        return f"http://{host!s}:{port}/v1"

    def __enter__(self) -> Gateway:
        backend, secret = self.backend, self.secret

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return  # quiet; usage is in the meter

            def _send(self, status: int, payload: dict) -> None:
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_POST(self) -> None:  # noqa: N802 - http.server API
                if self.headers.get("Authorization") != f"Bearer {secret}":
                    self._send(401, {"error": {"message": "bad local secret"}})
                    return
                if not self.path.rstrip("/").endswith("/chat/completions"):
                    self._send(404, {"error": {"message": "only /v1/chat/completions"}})
                    return
                length = int(self.headers.get("Content-Length") or 0)
                try:
                    body = json.loads(self.rfile.read(length) or b"{}")
                except ValueError:
                    self._send(400, {"error": {"message": "invalid JSON"}})
                    return
                status, payload = backend.complete(body)
                self._send(status, payload)

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
        if self._thread is not None:
            self._thread.join(timeout=5)

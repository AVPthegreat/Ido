"""TR-005 "Model Routing per Agent": which model serves which agent.

The TRD assigns models per agent to balance reasoning depth against cost:

    agent      TRD model                      Ido default (env override)
    security   Claude 3.5 Sonnet              anthropic/claude-sonnet-5-5 (IDO_LLM_MODEL_SECURITY)
    logic      Claude 3.5 Haiku / GPT-4o-mini anthropic/claude-haiku-5-5  (IDO_LLM_MODEL_LOGIC)
    quality    Claude 3.5 Haiku / GPT-4o-mini anthropic/claude-haiku-5-5  (IDO_LLM_MODEL_QUALITY)

The 3.5-generation models named in the TRD are retired, so the defaults are
their current successors. Ido's extra stages follow the same rule: triage and
judge are cheap classification/ranking (Haiku), the G2 verifier is the
precision gate and gets the deeper model (Sonnet; also a different model from
the Haiku specialists it checks, which avoids correlated errors).

Ido runs six focused specialists; each belongs to one TRD agent:
    security                          -> security agent
    correctness, concurrency          -> logic agent
    performance, tests, style         -> quality agent
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field

from ido.core.config import Settings, get_settings
from ido.core.errors import ConfigurationError
from ido.llm.client import LiteLLMClient, LLMClient

ROLES = (
    "reviewer",
    "triage",
    "security",
    "logic",
    "quality",
    "verifier",
    "judge",
    "fix",
    "proof",
)

SPECIALIST_AGENT = {
    "security": "security",
    "money": "security",  # ido.moneyguard focused pass: the deeper security model
    "correctness": "logic",
    "concurrency": "logic",
    "performance": "quality",
    "tests": "quality",
    "style": "quality",
}

# deeper reasoning where the TRD asks for it; low effort for the cheap agents
_EFFORT = {
    "reviewer": "medium",
    "security": "medium",
    "verifier": "medium",
    "fix": "medium",
    "proof": "medium",
    "triage": "low",
    "logic": "low",
    "quality": "low",
    "judge": "low",
}


def model_for_role(role: str, settings: Settings | None = None) -> str:
    s = settings or get_settings()
    per_role = {
        "reviewer": s.llm_model,
        "triage": s.llm_model_triage,
        "security": s.llm_model_security,
        "logic": s.llm_model_logic,
        "quality": s.llm_model_quality,
        "verifier": s.llm_model_verifier,
        "judge": s.llm_model_judge,
        "fix": s.llm_model_fix,
        "proof": s.llm_model_proof,
    }
    return per_role.get(role) or s.llm_model


@dataclass
class ModelRouter:
    """Role -> client map. Unknown roles fall back to `default`."""

    default: LLMClient
    clients: dict[str, LLMClient] = field(default_factory=dict)

    def for_role(self, role: str) -> LLMClient:
        return self.clients.get(role, self.default)

    def for_specialist(self, specialist: str) -> LLMClient:
        return self.for_role(SPECIALIST_AGENT.get(specialist, "quality"))

    def model_of(self, role: str) -> str:
        return str(getattr(self.for_role(role), "model", "unknown"))

    def table(self) -> dict[str, str]:
        """role -> model id, for the audit trail and /api/admin/spend."""
        return {role: self.model_of(role) for role in ROLES}

    def map_clients(self, wrap: Callable[[str, LLMClient], LLMClient]) -> ModelRouter:
        return ModelRouter(
            default=wrap("default", self.default),
            clients={role: wrap(role, self.for_role(role)) for role in ROLES},
        )

    @classmethod
    def single(
        cls,
        llm: LLMClient,
        *,
        triage: LLMClient | None = None,
        verifier: LLMClient | None = None,
        judge: LLMClient | None = None,
    ) -> ModelRouter:
        """Everything on one client (tests, FakeLLM, offline demo)."""
        clients: dict[str, LLMClient] = {}
        if triage is not None:
            clients["triage"] = triage
        if verifier is not None:
            clients["verifier"] = verifier
        if judge is not None:
            clients["judge"] = judge
        return cls(default=llm, clients=clients)


# The proof role's client makes no transport retries and has no fallback
# model, so one structured() call is at most PROOF_MODEL_CALLS provider calls
# (the first and the one repair re-ask on a contract violation), each capped
# at IDO_LLM_TIMEOUT. The proof job budget reserves exactly that
# (ido.proof.stage.ProofConfig.model_timeout_s): a slow or failing model can
# never push the job past its budget. A failed proof call leaves the finding
# as posted, so a retry is not worth minutes of the budget.
PROOF_MODEL_CALLS = 2


def proof_client(
    model: str,
    *,
    cache: bool | None = None,
    completion: Callable[..., object] | None = None,
    sleep: Callable[[float], None] | None = None,
) -> LiteLLMClient:
    """The proof role's client: max_retries=0, no fallback model."""
    extra: dict = {"completion": completion}
    if sleep is not None:
        extra["sleep"] = sleep
    return LiteLLMClient(
        model=model,
        cache=cache,
        reasoning_effort=_EFFORT["proof"],
        max_retries=0,
        fallback_model="",
        **extra,
    )


def build_router(*, cache: bool | None = None, settings: Settings | None = None) -> ModelRouter:
    """Real clients per role from settings. Fails fast on missing credentials."""
    s = settings or get_settings()
    if not s.llm_api_key and not s.llm_base_url:
        raise ConfigurationError(
            "IDO_LLM_API_KEY is not set (and no IDO_LLM_BASE_URL for a local model). "
            "Set it, or run offline with `ido demo` / `ido review-local --fake`."
        )
    built: dict[tuple[str, str], LLMClient] = {}
    clients: dict[str, LLMClient] = {}
    for role in ROLES:
        model = model_for_role(role, s)
        if role == "proof":
            clients[role] = proof_client(model, cache=cache)  # never shared: no retries
            continue
        effort = _EFFORT.get(role, "low")
        key = (model, effort)
        if key not in built:
            built[key] = LiteLLMClient(model=model, cache=cache, reasoning_effort=effort)
        clients[role] = built[key]
    return ModelRouter(default=clients["reviewer"], clients=clients)

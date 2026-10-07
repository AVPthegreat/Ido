"""ID generation helpers (request ids now; finding/fix ids in later phases)."""

from __future__ import annotations

import secrets
import string

_ALPHABET = string.ascii_uppercase + string.digits


def new_request_id() -> str:
    return secrets.token_hex(6)


def short_id(prefix: str, length: int = 5) -> str:
    """Human-referenceable id like F-3K7QD (no ambiguous 0/O/1/I)."""
    safe = "".join(c for c in _ALPHABET if c not in "01IO")
    return f"{prefix}-{''.join(secrets.choice(safe) for _ in range(length))}"

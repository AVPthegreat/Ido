"""GitHub webhook signature verification (HMAC-SHA256 over the raw body).

GitHub signs every webhook delivery with the App's webhook secret:
    X-Hub-Signature-256: sha256=<hex hmac-sha256(secret, raw_body)>

The verification MUST run against the raw request bytes — never re-serialized
JSON — before parsing, or the guarantee is void.
"""

from __future__ import annotations

import hashlib
import hmac

_SHA256_PREFIX = "sha256="


def compute_signature(secret: str | bytes, payload: bytes) -> str:
    """Produce the header value GitHub would send. Used by tests and fixtures."""
    if isinstance(secret, str):
        secret = secret.encode("utf-8")
    digest = hmac.new(secret, payload, hashlib.sha256).hexdigest()
    return f"{_SHA256_PREFIX}{digest}"


def verify_signature(secret: str | bytes, payload: bytes, signature_header: str | None) -> bool:
    """Constant-time check. False on missing header, wrong algorithm, or tamper."""
    if not signature_header:
        return False
    expected = compute_signature(secret, payload)
    return hmac.compare_digest(expected, signature_header.strip())

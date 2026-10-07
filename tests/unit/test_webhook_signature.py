"""Webhook signature verification — the security-critical Phase 0 unit.

Includes hardcoded digests computed independently with the stdlib so a
regression in compute_signature is caught even if the helper itself drifts.
"""

from __future__ import annotations

import hashlib
import hmac

from ido.github.webhook import compute_signature, verify_signature

SECRET = "ido-test-secret"
BODY = b'{"action": "opened", "pull_request": {"number": 7}}'

# Independent of ido code: sha256 hmac of (SECRET, BODY) — keep in sync deliberately.
KNOWN_DIGEST = "894166f2889c3dbfed2bb455bdeb4d6c92e2df8041928c295b336f669120f414"
KNOWN_EMPTY_BODY_SECRET_K = "8bb990c40a7d61cb97597a942125025be50ac8beb74436e3735b98893a7f6620"


class TestComputeSignature:
    def test_matches_independently_computed_digest(self) -> None:
        assert compute_signature(SECRET, BODY) == f"sha256={KNOWN_DIGEST}"

    def test_stdlib_cross_check(self) -> None:
        expected = "sha256=" + hmac.new(SECRET.encode(), BODY, hashlib.sha256).hexdigest()
        assert compute_signature(SECRET, BODY) == expected

    def test_empty_body(self) -> None:
        assert compute_signature(b"k", b"") == f"sha256={KNOWN_EMPTY_BODY_SECRET_K}"


class TestVerifySignature:
    def test_valid_signature(self) -> None:
        header = compute_signature(SECRET, BODY)
        assert verify_signature(SECRET, BODY, header) is True

    def test_tampered_payload_rejected(self) -> None:
        header = compute_signature(SECRET, BODY)
        assert verify_signature(SECRET, BODY + b" ", header) is False

    def test_wrong_secret_rejected(self) -> None:
        header = compute_signature("other-secret", BODY)
        assert verify_signature(SECRET, BODY, header) is False

    def test_missing_header_rejected(self) -> None:
        assert verify_signature(SECRET, BODY, None) is False
        assert verify_signature(SECRET, BODY, "") is False

    def test_garbage_header_rejected(self) -> None:
        assert verify_signature(SECRET, BODY, "not-a-signature") is False

    def test_wrong_algorithm_prefix_rejected(self) -> None:
        assert verify_signature(SECRET, BODY, "sha1=abc123") is False

    def test_header_whitespace_is_tolerated(self) -> None:
        header = compute_signature(SECRET, BODY)
        assert verify_signature(SECRET, BODY, f"  {header}  ") is True

    def test_secret_accepts_str_and_bytes(self) -> None:
        header = compute_signature(SECRET, BODY)
        assert verify_signature(SECRET.encode(), BODY, header) is True

"""Per-repository webhook keys for the production-error intake (docs/prodfix.md).

Each repository gets its OWN signing secret, bound to it and to its GitHub
installation when the key is created:

    key id   pfk_<12 random chars>   in the URL: POST /api/webhooks/errors/<key id>
    secret   <43 random url-safe chars>  shown once; stored ENCRYPTED

The intake looks the key up by id, verifies the signature with that key's
secret, and takes the repository from the key row. A body or `?repo=` that
names another repository is refused, so one leaked secret can at most file
errors against its own repository.

Storage. HMAC needs the raw secret on both sides, so it cannot be a one-way
hash like an API key (ido.api.v1.auth). It is encrypted with Fernet
(AES-128-CBC + HMAC-SHA256) under a key derived from IDO_PRODFIX_SECRETS_KEY,
which lives only in the server environment: a database dump alone does not
reveal any secret. No master key = the intake is off (fail closed).

Signatures (HMAC-SHA256, constant-time compare, over the RAW body bytes):
  - Ido / generic senders:
        X-Ido-Timestamp: <unix seconds>
        X-Ido-Signature: sha256=<hex HMAC(secret, "<timestamp>." + body)>
    the timestamp is inside the MAC, so a captured delivery cannot be
    re-dated; it must be within IDO_PRODFIX_SIGNATURE_MAX_AGE_SECONDS (300).
  - Sentry integration webhooks:
        Sentry-Hook-Timestamp: <unix seconds>
        Sentry-Hook-Signature: <hex HMAC(secret, body)>
    Sentry does not sign its timestamp (an attacker who captured a
    delivery can re-date it), so both schemes also go through a replay
    cache SHARED by every API worker (Redis, SET NX with a 10-minute TTL,
    IDO_PRODFIX_REPLAY_TTL_SECONDS, never shorter than twice the timestamp
    window: Settings.prodfix_replay_ttl_effective): the same signature AND the same
    delivery id (Sentry's `Request-ID`, the optional `X-Ido-Delivery`) are
    each accepted once. Redis unreachable = the delivery is refused (503,
    the sender retries), never accepted unchecked. A replay after the TTL
    is outside the timestamp window for the Ido scheme; for Sentry it can
    at most bump an existing incident's counter (fingerprint dedupe), and
    never starts a second fix job.

Rotation: `rotate` creates a new key and expires the old one, now or after a
short grace period so the sender can switch without dropping errors.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import string
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from ido.audit.service import audit
from ido.db.models import Repository
from ido.db.models_prodfix import ProdfixWebhookKey

KEY_PREFIX = "pfk_"
_ALPHABET = string.ascii_lowercase + string.digits
MIN_MASTER_KEY_CHARS = 32
ACTOR = "ido-prodfix"


class WebhookKeyError(ValueError):
    """A key cannot be created / rotated (shown to the operator)."""


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


# --- encryption at rest -----------------------------------------------------------


def cipher(master_key: str) -> Fernet | None:
    """Fernet for the per-repo secrets, or None when no usable master key is set."""
    if len(master_key or "") < MIN_MASTER_KEY_CHARS:
        return None
    raw = hashlib.sha256(b"ido-prodfix-webhook-secrets|" + master_key.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(raw))


def _encrypt(master_key: str, secret: str) -> str:
    f = cipher(master_key)
    if f is None:
        raise WebhookKeyError(
            f"IDO_PRODFIX_SECRETS_KEY must be set (at least {MIN_MASTER_KEY_CHARS} characters)"
        )
    return f.encrypt(secret.encode("utf-8")).decode("ascii")


def _decrypt(master_key: str, token: str) -> str | None:
    f = cipher(master_key)
    if f is None:
        return None
    try:
        return f.decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return None


# --- key lifecycle ------------------------------------------------------------------


def _new_key_id() -> str:
    return KEY_PREFIX + "".join(secrets.choice(_ALPHABET) for _ in range(12))


def _active_repository(session: Session, full_name: str) -> Repository:
    repo = session.scalar(
        select(Repository).where(Repository.full_name == full_name, Repository.is_active.is_(True))
    )
    if repo is None:
        raise WebhookKeyError(f"{full_name} is not an installed, active repository in Ido")
    return repo


def active_keys(session: Session, full_name: str, now: datetime | None = None) -> list:
    now = now or _now()
    return list(
        session.scalars(
            select(ProdfixWebhookKey)
            .where(
                ProdfixWebhookKey.repository_full_name == full_name,
                or_(ProdfixWebhookKey.expires_at.is_(None), ProdfixWebhookKey.expires_at > now),
            )
            .order_by(ProdfixWebhookKey.id)
        )
    )


def create_key(
    session: Session,
    full_name: str,
    *,
    master_key: str,
    actor: str,
    secret: str | None = None,
) -> tuple[ProdfixWebhookKey, str]:
    """A new key for an installed repository. Returns (row, plaintext secret).

    `secret`: import one instead of generating it (a Sentry integration's
    client secret, which Sentry chooses). Refuses when the repository already
    has an active key: use rotate."""
    repo = _active_repository(session, full_name)
    if active_keys(session, full_name):
        raise WebhookKeyError(f"{full_name} already has an active key; use `rotate`")
    return _insert(session, repo, master_key=master_key, actor=actor, secret=secret)


def _insert(
    session: Session, repo: Repository, *, master_key: str, actor: str, secret: str | None
) -> tuple[ProdfixWebhookKey, str]:
    plain = secret if secret is not None else secrets.token_urlsafe(32)
    if len(plain) < 16:
        raise WebhookKeyError("an imported secret must be at least 16 characters")
    row = ProdfixWebhookKey(
        key_id=_new_key_id(),
        repository_full_name=repo.full_name,
        installation_id=repo.installation_id,
        secret_encrypted=_encrypt(master_key, plain),
        created_by=actor[:200],
    )
    session.add(row)
    session.flush()
    audit(
        session,
        actor=actor,
        action="prodfix_key_created",
        entity_type="prodfix_webhook_key",
        entity_id=row.key_id,
        payload={"repository": repo.full_name, "imported": secret is not None},
    )
    return row, plain


def rotate_key(
    session: Session,
    full_name: str,
    *,
    master_key: str,
    actor: str,
    grace_minutes: int = 0,
    secret: str | None = None,
) -> tuple[ProdfixWebhookKey, str]:
    """New key; every older key expires now (or after `grace_minutes`, max 1 day)."""
    repo = _active_repository(session, full_name)
    grace = max(0, min(int(grace_minutes), 24 * 60))
    until = _now() + timedelta(minutes=grace)
    old = active_keys(session, full_name)
    for k in old:
        k.expires_at = until
    row, plain = _insert(session, repo, master_key=master_key, actor=actor, secret=secret)
    audit(
        session,
        actor=actor,
        action="prodfix_key_rotated",
        entity_type="prodfix_webhook_key",
        entity_id=row.key_id,
        payload={
            "repository": full_name,
            "expired": [k.key_id for k in old],
            "grace_minutes": grace,
        },
    )
    return row, plain


def revoke_keys(session: Session, full_name: str, *, actor: str) -> list[str]:
    """Expire every active key of the repository now. Returns their ids."""
    now = _now()
    old = active_keys(session, full_name, now)
    for k in old:
        k.expires_at = now
    if old:
        audit(
            session,
            actor=actor,
            action="prodfix_key_revoked",
            entity_type="prodfix_webhook_key",
            entity_id=full_name,
            payload={"repository": full_name, "revoked": [k.key_id for k in old]},
        )
    return [k.key_id for k in old]


@dataclass(frozen=True)
class ResolvedKey:
    key_id: str
    repository: str
    installation_id: int
    secret: str


def resolve_key(
    session: Session, key_id: str, *, master_key: str, now: datetime | None = None
) -> ResolvedKey | None:
    """The active key with this id and its decrypted secret, or None."""
    if not key_id.startswith(KEY_PREFIX) or len(key_id) > 40:
        return None
    now = now or _now()
    row = session.scalar(select(ProdfixWebhookKey).where(ProdfixWebhookKey.key_id == key_id))
    if row is None or (row.expires_at is not None and row.expires_at <= now):
        return None
    secret = _decrypt(master_key, row.secret_encrypted)
    if not secret:
        return None
    return ResolvedKey(row.key_id, row.repository_full_name, row.installation_id, secret)


def touch(session: Session, key_id: str) -> None:
    row = session.scalar(select(ProdfixWebhookKey).where(ProdfixWebhookKey.key_id == key_id))
    if row is not None:
        row.last_used_at = _now()


# --- signatures ------------------------------------------------------------------------


def _mac(secret: str, data: bytes) -> str:
    return hmac.new(secret.encode("utf-8"), data, hashlib.sha256).hexdigest()


def sign(secret: str, body: bytes, timestamp: int | None = None) -> dict[str, str]:
    """The headers a generic sender adds (tests, the demo reporter)."""
    ts = str(int(time.time() if timestamp is None else timestamp))
    return {
        "X-Ido-Timestamp": ts,
        "X-Ido-Signature": "sha256=" + _mac(secret, ts.encode("ascii") + b"." + body),
    }


def sign_sentry(secret: str, body: bytes, timestamp: int | None = None) -> dict[str, str]:
    ts = str(int(time.time() if timestamp is None else timestamp))
    return {"Sentry-Hook-Timestamp": ts, "Sentry-Hook-Signature": _mac(secret, body)}


@dataclass(frozen=True)
class SignatureCheck:
    ok: bool
    reason: str = ""
    signature: str = ""  # the accepted signature (replay cache key)
    scheme: str = ""  # "ido" (X-Ido-Signature) | "sentry" (Sentry-Hook-Signature)


def _timestamp_ok(raw: str | None, now: float, max_age: int) -> bool:
    if not raw or not raw.strip().isdigit() or len(raw.strip()) > 12:
        return False
    return abs(now - int(raw.strip())) <= max_age


def verify_signature(
    secret: str,
    body: bytes,
    headers: dict[str, str],
    *,
    max_age: int = 300,
    now: float | None = None,
) -> SignatureCheck:
    """Check one delivery's headers (lower-cased names) against `secret`."""
    if not secret:
        return SignatureCheck(False, "no secret")
    now = time.time() if now is None else now
    ido_sig = (headers.get("x-ido-signature") or "").strip()
    if ido_sig:
        ts = headers.get("x-ido-timestamp")
        if not _timestamp_ok(ts, now, max_age):
            return SignatureCheck(False, "missing or stale X-Ido-Timestamp")
        want = "sha256=" + _mac(secret, str(ts).strip().encode("ascii") + b"." + body)
        if hmac.compare_digest(want.encode("ascii"), ido_sig.encode("utf-8", "replace")):
            return SignatureCheck(True, signature=want, scheme="ido")
        return SignatureCheck(False, "bad signature")
    sentry_sig = (headers.get("sentry-hook-signature") or "").strip()
    if sentry_sig:
        if not _timestamp_ok(headers.get("sentry-hook-timestamp"), now, max_age):
            return SignatureCheck(False, "missing or stale Sentry-Hook-Timestamp")
        want = _mac(secret, body)
        if hmac.compare_digest(want.encode("ascii"), sentry_sig.encode("utf-8", "replace")):
            return SignatureCheck(True, signature="sentry:" + want, scheme="sentry")
        return SignatureCheck(False, "bad signature")
    return SignatureCheck(False, "no signature header")


class ReplayStore(Protocol):
    def first_time(self, key: str) -> bool: ...

    def forget(self, key: str) -> None: ...


class ReplayUnavailable(RuntimeError):
    """The shared replay cache cannot be reached: refuse the delivery."""


def replay_keys(key_id: str, check: SignatureCheck, headers: dict[str, str]) -> list[str]:
    """What one delivery claims in the replay cache: its signature, and its
    delivery id when the sender gave one (lower-cased header names)."""
    keys = [f"sig:{key_id}:{check.signature}"]
    delivery = (headers.get("request-id") or headers.get("x-ido-delivery") or "").strip()
    if delivery:
        keys.append(f"delivery:{key_id}:{delivery[:200]}")
    return keys


class RedisReplayCache:
    """Replay cache shared by every API worker: one Redis key per claim,
    SET NX EX ttl. Keys are hashed (a header value never becomes a raw key)."""

    PREFIX = "ido:prodfix:replay:"

    def __init__(self, client: Any, ttl: int = 600) -> None:
        self.client = client
        self.ttl = max(1, int(ttl))

    def _key(self, key: str) -> str:
        return self.PREFIX + hashlib.sha256(key.encode("utf-8")).hexdigest()

    def first_time(self, key: str) -> bool:
        try:
            return bool(self.client.set(self._key(key), b"1", nx=True, ex=self.ttl))
        except Exception as exc:  # noqa: BLE001 - unknown = not accepted
            raise ReplayUnavailable(type(exc).__name__) from exc

    def forget(self, key: str) -> None:
        try:
            self.client.delete(self._key(key))
        except Exception:  # noqa: BLE001 - the key expires with its TTL anyway
            return


class ReplayCache:
    """In-process replay cache (tests, single-process tools). The API uses
    RedisReplayCache so that every worker shares one cache."""

    def __init__(self, window: float = 600.0, max_entries: int = 100_000) -> None:
        self.window = window
        self.max_entries = max_entries
        self._seen: OrderedDict[str, float] = OrderedDict()
        self._lock = threading.Lock()

    def first_time(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            while self._seen:
                oldest, at = next(iter(self._seen.items()))
                if at > now - self.window and len(self._seen) < self.max_entries:
                    break
                del self._seen[oldest]
            if key in self._seen:
                return False
            self._seen[key] = now
            return True

    def forget(self, key: str) -> None:
        """Allow one more delivery with this signature (the first one was not stored)."""
        with self._lock:
            self._seen.pop(key, None)

    def reset(self) -> None:
        with self._lock:
            self._seen.clear()


def claim_delivery(store: ReplayStore, keys: list[str]) -> bool:
    """True when NONE of the delivery's keys was seen; then all are claimed.
    A seen key leaves the ones this call claimed in place (a replay keeps
    its own claims: harmless, they expire).

    Raises ReplayUnavailable when the cache fails part-way; the claims this
    call already made are released first, so the sender's retry of the same
    delivery (answered 503) is not refused later as a replay of itself."""
    claimed: list[str] = []
    fresh = True
    try:
        for k in keys:
            if store.first_time(k):
                claimed.append(k)
            else:
                fresh = False
    except ReplayUnavailable:
        for k in claimed:
            store.forget(k)
        raise
    return fresh

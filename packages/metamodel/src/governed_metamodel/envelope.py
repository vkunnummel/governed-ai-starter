"""Canonical HMAC-SHA256 signed envelope between platform core and stateless inference runtime.

The platform computes ``allowed_backends`` and signs it together with the
scrubbed payload, capability metadata, and bounded expiry. The stateless
inference runtime verifies the signature (supporting dual-secret rotation),
validates TTL/clock-skew bounds, and enforces ``chosen_backend in allowed_backends``.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets as stdlib_secrets
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from governed_metamodel.capabilities import Authority, CapabilityRole, QualityTier

ENVELOPE_VERSION = 1
_DOMAIN_PREFIX = b"governed-metamodel:envelope:v1\n"
MIN_SECRET_BYTES = 16
DEFAULT_TTL_SECONDS = 60
MAX_TTL_SECONDS = 300


class EnvelopeError(ValueError):
    """Base error raised when an envelope fails cryptographic or policy verification."""


class EnvelopeSignatureError(EnvelopeError):
    """Raised when HMAC-SHA256 verification fails."""


class EnvelopeExpiredError(EnvelopeError):
    """Raised when an envelope is expired, post-dated, or exceeds TTL limits."""


class BackendNotAllowedError(EnvelopeError):
    """Raised when an inference runtime attempts to execute a backend outside allowed_backends."""


def _freeze_value(value: Any) -> Any:
    """Recursively freeze JSON-like structures so SignedEnvelope.payload is immutable."""
    if isinstance(value, Mapping):
        return MappingProxyType({str(k): _freeze_value(v) for k, v in value.items()})
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_value(v) for v in value)
    return value


def unfreeze_value(value: Any) -> Any:
    """Convert frozen payload structures back into plain JSON-serializable objects."""
    if isinstance(value, Mapping):
        return {str(k): unfreeze_value(v) for k, v in value.items()}
    if isinstance(value, tuple):
        return [unfreeze_value(v) for v in value]
    return value


def _strict_int(value: Any, field_name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise EnvelopeError(f"{field_name} must be an integer")
    return value


@dataclass(frozen=True)
class SignedEnvelope:
    """Immutable HMAC-SHA256 signed request envelope."""

    version: int
    request_id: str
    capability_id: str
    capability_role: CapabilityRole
    authority: Authority
    required_quality: QualityTier
    effective_sensitivity: str
    allowed_backends: tuple[str, ...]
    payload: Mapping[str, Any]
    issued_at: int
    expires_at: int
    signature: str
    destination_id: str = ""

    def __post_init__(self) -> None:
        if isinstance(self.allowed_backends, (str, bytes)):
            raise TypeError("allowed_backends must be an iterable of backend IDs, not a string")
        object.__setattr__(self, "allowed_backends", tuple(sorted(set(self.allowed_backends))))
        object.__setattr__(self, "payload", _freeze_value(dict(self.payload)))

    def unfrozen_payload(self) -> dict[str, Any]:
        """Return a mutable deep copy of ``payload``."""
        return unfreeze_value(self.payload)

    def canonical_body(self) -> dict[str, Any]:
        """Return the unsigned canonical dictionary covered by the HMAC signature."""
        return {
            **({"destination_id": self.destination_id} if self.destination_id else {}),
            "version": self.version,
            "request_id": self.request_id,
            "capability_id": self.capability_id,
            "capability_role": self.capability_role.value,
            "authority": self.authority.value,
            "required_quality": self.required_quality.value,
            "effective_sensitivity": self.effective_sensitivity,
            "allowed_backends": list(self.allowed_backends),
            "payload": self.unfrozen_payload(),
            "issued_at": self.issued_at,
            "expires_at": self.expires_at,
        }

    def to_dict(self) -> dict[str, Any]:
        """Serialize the signed envelope to a JSON-safe dictionary."""
        out = self.canonical_body()
        out["signature"] = self.signature
        return out

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> SignedEnvelope:
        """Deserialize a dictionary into a SignedEnvelope (does not verify signature)."""
        try:
            raw_backends = data["allowed_backends"]
            if isinstance(raw_backends, (str, bytes)) or not isinstance(raw_backends, (list, tuple, set, frozenset)):
                raise EnvelopeError("allowed_backends must be a JSON array of strings")
            if not all(isinstance(b, str) for b in raw_backends):
                raise EnvelopeError("allowed_backends entries must be strings")
            raw_payload = data["payload"]
            if not isinstance(raw_payload, Mapping):
                raise EnvelopeError("payload must be a JSON object")
            raw_sig = data["signature"]
            if not isinstance(raw_sig, str):
                raise EnvelopeError("signature must be a string")
            return cls(
                version=_strict_int(data["version"], "version"),
                request_id=str(data["request_id"]),
                capability_id=str(data["capability_id"]),
                capability_role=CapabilityRole(data["capability_role"]),
                authority=Authority(data["authority"]),
                required_quality=QualityTier(data["required_quality"]),
                effective_sensitivity=str(data["effective_sensitivity"]),
                allowed_backends=tuple(raw_backends),
                payload=dict(raw_payload),
                issued_at=_strict_int(data["issued_at"], "issued_at"),
                expires_at=_strict_int(data["expires_at"], "expires_at"),
                signature=raw_sig,
                destination_id=str(data.get("destination_id", "")),
            )
        except EnvelopeError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise EnvelopeError(f"malformed signed envelope: {exc}") from exc


def _to_secret_bytes(secret: bytes | str) -> bytes:
    raw = secret.encode("utf-8") if isinstance(secret, str) else bytes(secret)
    if len(raw) < MIN_SECRET_BYTES:
        raise ValueError(f"signing secret must be at least {MIN_SECRET_BYTES} bytes")
    return raw


def _compute_mac(body: Mapping[str, Any], secret: bytes) -> str:
    canonical = json.dumps(
        body,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
        allow_nan=False,
    ).encode("utf-8")
    return hmac.new(secret, _DOMAIN_PREFIX + canonical, hashlib.sha256).hexdigest()


def sign_envelope(
    *,
    capability_id: str,
    capability_role: CapabilityRole,
    authority: Authority,
    required_quality: QualityTier,
    effective_sensitivity: str,
    allowed_backends: Iterable[str],
    payload: Mapping[str, Any],
    secret: bytes | str,
    destination_id: str = "",
    request_id: str | None = None,
    now: int | None = None,
    ttl_seconds: int = DEFAULT_TTL_SECONDS,
) -> SignedEnvelope:
    """Create and sign a ``SignedEnvelope`` with bounded TTL."""
    if not (1 <= ttl_seconds <= MAX_TTL_SECONDS):
        raise ValueError(f"ttl_seconds must be between 1 and {MAX_TTL_SECONDS}")
    secret_bytes = _to_secret_bytes(secret)
    issued = int(time.time()) if now is None else int(now)
    expires = issued + int(ttl_seconds)
    req_id = request_id or stdlib_secrets.token_hex(16)
    sorted_backends = tuple(sorted(set(allowed_backends)))
    draft = SignedEnvelope(
        version=ENVELOPE_VERSION,
        request_id=req_id,
        capability_id=capability_id,
        capability_role=capability_role,
        authority=authority,
        required_quality=required_quality,
        effective_sensitivity=effective_sensitivity,
        allowed_backends=sorted_backends,
        payload=payload,
        issued_at=issued,
        expires_at=expires,
        signature="",
        destination_id=destination_id,
    )
    sig = _compute_mac(draft.canonical_body(), secret_bytes)
    return SignedEnvelope(
        version=draft.version,
        request_id=draft.request_id,
        capability_id=draft.capability_id,
        capability_role=draft.capability_role,
        authority=draft.authority,
        required_quality=draft.required_quality,
        effective_sensitivity=draft.effective_sensitivity,
        allowed_backends=draft.allowed_backends,
        payload=draft.payload,
        issued_at=draft.issued_at,
        expires_at=draft.expires_at,
        signature=sig,
        destination_id=draft.destination_id,
    )


def verify_envelope(
    envelope: SignedEnvelope,
    secrets: Sequence[bytes | str],
    *,
    now: int | None = None,
    max_clock_skew: int = 10,
    max_ttl: int = MAX_TTL_SECONDS,
) -> SignedEnvelope:
    """Verify HMAC signature (with dual-secret rotation) and temporal bounds fail-closed."""
    if envelope.version != ENVELOPE_VERSION:
        raise EnvelopeError(f"unsupported envelope version: {envelope.version}")
    if not secrets:
        raise ValueError("verify_envelope requires at least one secret")
    if max_clock_skew < 0:
        raise ValueError("max_clock_skew must be non-negative")

    body = envelope.canonical_body()
    sig_bytes = envelope.signature.encode("utf-8")
    matched = False
    for secret in secrets:
        secret_bytes = _to_secret_bytes(secret)
        expected = _compute_mac(body, secret_bytes).encode("utf-8")
        if hmac.compare_digest(expected, sig_bytes):
            matched = True
    if not matched:
        raise EnvelopeSignatureError("envelope HMAC signature verification failed")

    current = int(time.time()) if now is None else int(now)
    if envelope.expires_at < envelope.issued_at:
        raise EnvelopeExpiredError("envelope expires_at precedes issued_at")
    if envelope.expires_at - envelope.issued_at > max_ttl:
        raise EnvelopeExpiredError("envelope TTL exceeds maximum allowed window")
    if envelope.issued_at > current + max_clock_skew:
        raise EnvelopeExpiredError("envelope issued_at is too far in the future")
    if current > envelope.expires_at + max_clock_skew:
        raise EnvelopeExpiredError("envelope has expired")

    return envelope


def assert_backend_allowed(envelope: SignedEnvelope, chosen_backend_id: str) -> None:
    """Fail-closed check ensuring a runtime never executes outside ``envelope.allowed_backends``."""
    if chosen_backend_id not in envelope.allowed_backends:
        raise BackendNotAllowedError(
            f"backend {chosen_backend_id!r} is not in signed allowed_backends "
            f"{envelope.allowed_backends!r}"
        )

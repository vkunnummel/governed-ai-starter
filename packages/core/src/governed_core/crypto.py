"""Application-layer encryption (AES-256-GCM + AAD), lookup HMACs, and token hashing.

- ``DATA_KEYS`` holds one or more rotatable 32-byte keys (``id:base64url,...``).
  The first key seals new values; any listed key opens existing ciphertexts.
- Every ciphertext binds AAD = ``header || <table>.<column>|<group_uuid>|<row_uuid>``
  so ciphertexts cannot be transplanted across rows, columns, or tenants.
- ``LOOKUP_KEY`` is a separate 32-byte key (must differ from every key in
  ``DATA_KEYS``) used for HMAC-SHA256 lookup hashes and the scrypt2 pepper.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
from typing import Any
from uuid import UUID

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VERSION = 1
NONCE_BYTES = 12
KEY_BYTES = 32

_cache_lock = threading.Lock()
_cache: dict[str, Any] = {}


def _decode_key(raw: str, label: str) -> bytes:
    padded = raw.strip() + "=" * (-len(raw.strip()) % 4)
    try:
        key = base64.urlsafe_b64decode(padded.encode("ascii"))
    except Exception as exc:
        raise ValueError(f"{label} must be urlsafe base64") from exc
    if len(key) != KEY_BYTES:
        raise ValueError(f"{label} must decode to exactly {KEY_BYTES} bytes")
    return key


def clear_key_cache() -> None:
    """Reset cached keys (used by tests when rotating environment variables)."""
    with _cache_lock:
        _cache.clear()


def _load_keys() -> tuple[int, dict[int, AESGCM], bytes]:
    raw_data = os.environ.get("DATA_KEYS", "").strip()
    raw_lookup = os.environ.get("LOOKUP_KEY", "").strip()
    fingerprint = (raw_data, raw_lookup)
    with _cache_lock:
        if _cache.get("fp") == fingerprint:
            return _cache["active_id"], _cache["ciphers"], _cache["lookup"]

        if not raw_data:
            raise RuntimeError("DATA_KEYS is not set")
        if not raw_lookup:
            raise RuntimeError("LOOKUP_KEY is not set")

        lookup_key = _decode_key(raw_lookup, "LOOKUP_KEY")
        ciphers: dict[int, AESGCM] = {}
        active_id: int | None = None
        for entry in (item.strip() for item in raw_data.split(",") if item.strip()):
            if ":" not in entry:
                raise ValueError("DATA_KEYS entries must have format '<id>:<base64url-key>'")
            id_str, key_str = entry.split(":", 1)
            key_id = int(id_str)
            if not (1 <= key_id <= 255):
                raise ValueError("DATA_KEYS key id must be between 1 and 255")
            if key_id in ciphers:
                raise ValueError(f"duplicate DATA_KEYS key id: {key_id}")
            key_bytes = _decode_key(key_str, f"DATA_KEYS[{key_id}]")
            if hmac.compare_digest(key_bytes, lookup_key):
                raise ValueError("LOOKUP_KEY must be distinct from every key in DATA_KEYS")
            ciphers[key_id] = AESGCM(key_bytes)
            if active_id is None:
                active_id = key_id

        if active_id is None:
            raise RuntimeError("DATA_KEYS must contain at least one key")

        _cache["active_id"] = active_id
        _cache["ciphers"] = ciphers
        _cache["lookup"] = lookup_key
        _cache["fp"] = fingerprint
        return active_id, ciphers, lookup_key


def place(table: str, column: str, group_id: UUID | str, row_id: UUID | str) -> bytes:
    """Canonical AAD binding a ciphertext to a specific table, column, tenant, and row."""
    gid = str(UUID(str(group_id)))
    rid = str(UUID(str(row_id)))
    return f"{table}.{column}|{gid}|{rid}".encode()


def seal_bytes(data: bytes | None, aad: bytes) -> bytes | None:
    if data is None:
        return None
    active_id, ciphers, _ = _load_keys()
    header = bytes([VERSION, active_id])
    nonce = secrets.token_bytes(NONCE_BYTES)
    ct = ciphers[active_id].encrypt(nonce, data, header + aad)
    return header + nonce + ct


def open_bytes(blob: bytes | memoryview | None, aad: bytes) -> bytes | None:
    if blob is None:
        return None
    raw = bytes(blob)
    if len(raw) < 2 + NONCE_BYTES + 16:
        raise ValueError("ciphertext too short")
    version, key_id = raw[0], raw[1]
    if version != VERSION:
        raise ValueError(f"unsupported ciphertext version: {version}")
    _, ciphers, _ = _load_keys()
    cipher = ciphers.get(key_id)
    if cipher is None:
        raise ValueError(f"unknown encryption key_id: {key_id}")
    header = raw[:2]
    nonce = raw[2 : 2 + NONCE_BYTES]
    ct = raw[2 + NONCE_BYTES :]
    return cipher.decrypt(nonce, ct, header + aad)


def seal_text(value: str | None, aad: bytes) -> bytes | None:
    return None if value is None else seal_bytes(value.encode("utf-8"), aad)


def open_text(blob: bytes | memoryview | None, aad: bytes) -> str | None:
    raw = open_bytes(blob, aad)
    return None if raw is None else raw.decode("utf-8")


def seal_json(value: Any, aad: bytes) -> bytes | None:
    if value is None:
        return None
    encoded = json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return seal_bytes(encoded, aad)


def open_json(blob: bytes | memoryview | None, aad: bytes) -> Any:
    raw = open_bytes(blob, aad)
    return None if raw is None else json.loads(raw.decode("utf-8"))


def lookup_hash(text: str) -> str:
    """Deterministic HMAC-SHA256 digest using LOOKUP_KEY."""
    _, _, lookup_key = _load_keys()
    return hmac.new(lookup_key, text.encode("utf-8"), hashlib.sha256).hexdigest()


def hash_token(token: str) -> str:
    """Plain SHA-256 hex digest for high-entropy random tokens."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def passphrase_pepper() -> bytes:
    """Derive a domain-separated pepper for scrypt2 secret hashing."""
    _, _, lookup_key = _load_keys()
    return hmac.new(lookup_key, b"governed-core passphrase pepper v1", hashlib.sha256).digest()

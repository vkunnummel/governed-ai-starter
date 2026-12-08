"""Core security constants and scrypt2 peppered secret hashing."""

from __future__ import annotations

import hashlib
import hmac
import secrets

from governed_core import crypto

SESSION_TTL_SECONDS = 7 * 24 * 3600       # 7 days absolute
SESSION_IDLE_SECONDS = 24 * 3600          # 24h idle
UNDO_DAYS = 7
EXPORT_TOKEN_SECONDS = 300
MAX_TRASH_ITEMS = 200
MAX_TRASH_BYTES = 100 * 1024 * 1024

AI_PREVIEWS_PER_MINUTE = 60
AI_REQUESTS_PER_HOUR = 20
AI_REQUESTS_PER_HOUR_PER_GROUP = 40

_SCRYPT_N = 32768
_SCRYPT_R = 8
_SCRYPT_P = 1
_SCRYPT_MAXMEM = 64 * 1024 * 1024
_SCRYPT_DKLEN = 32


def _peppered(secret: str) -> bytes:
    return hmac.new(crypto.passphrase_pepper(), secret.encode("utf-8"), hashlib.sha256).digest()


def hash_secret(secret: str) -> str:
    """Hash a passphrase/PIN with peppered scrypt2."""
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(
        _peppered(secret),
        salt=salt,
        n=_SCRYPT_N,
        r=_SCRYPT_R,
        p=_SCRYPT_P,
        maxmem=_SCRYPT_MAXMEM,
        dklen=_SCRYPT_DKLEN,
    )
    return f"scrypt2${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_secret(secret: str, stored: str | None) -> bool:
    """Verify a passphrase/PIN against a stored scrypt2 hash in constant time."""
    if not stored or not stored.startswith("scrypt2$"):
        return False
    parts = stored.split("$")
    if len(parts) != 6:
        return False
    _, n_s, r_s, p_s, salt_hex, expected_hex = parts
    try:
        n, r, p = int(n_s), int(r_s), int(p_s)
        salt = bytes.fromhex(salt_hex)
        expected = bytes.fromhex(expected_hex)
    except ValueError:
        return False

    # Enforce strict parameter bounds so a malformed/tampered hash cannot trigger CPU/RAM DoS.
    if (
        n < 1024
        or n > 131072
        or (n & (n - 1)) != 0
        or not (1 <= r <= 16)
        or not (1 <= p <= 4)
        or len(salt) < 16
        or len(expected) != _SCRYPT_DKLEN
        or (128 * n * r) > _SCRYPT_MAXMEM
    ):
        return False

    try:
        actual = hashlib.scrypt(
            _peppered(secret),
            salt=salt,
            n=n,
            r=r,
            p=p,
            maxmem=_SCRYPT_MAXMEM,
            dklen=_SCRYPT_DKLEN,
        )
    except ValueError:
        return False
    return hmac.compare_digest(actual, expected)

"""Shared identifier validator and KEY=VALUE secret-file loader (pure Python stdlib)."""

from __future__ import annotations

import os
import re
from collections.abc import MutableMapping

IDENT_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SECRET_LINE_RE = re.compile(r"^([A-Z][A-Z0-9_]*)=(.*)$")


def validate_ident(value: str, label: str) -> str:
    """Validate a lowercase identifier (1..64 chars) fail-closed."""
    if not isinstance(value, str) or not IDENT_RE.match(value):
        raise ValueError(f"invalid {label}: {value!r}")
    return value


class SecretFileError(RuntimeError):
    """Raised when a secret file cannot be read or contains malformed syntax."""


def parse_secret_file(text: str, name: str = "secret file") -> dict[str, str]:
    """Parse KEY=VALUE lines without shell expansion; never echoes bad lines."""
    values: dict[str, str] = {}
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        match = _SECRET_LINE_RE.match(line)
        if not match:
            raise SecretFileError(f"{name}, line {number}: expected KEY=VALUE")
        values[match.group(1)] = match.group(2).strip()
    return values


def load_secret_files(environ: MutableMapping[str, str] | None = None) -> None:
    """Load comma-separated KEY=VALUE files from SECRET_FILES into ``environ`` via setdefault."""
    target = os.environ if environ is None else environ
    for path in filter(None, (p.strip() for p in target.get("SECRET_FILES", "").split(","))):
        try:
            with open(path, encoding="utf-8") as handle:
                text = handle.read()
        except OSError as exc:
            raise SecretFileError(f"cannot read secret file {path}: {exc.strerror}") from None
        for key, value in parse_secret_file(text, path).items():
            target.setdefault(key, value)

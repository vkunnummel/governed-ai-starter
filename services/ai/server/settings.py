"""Configuration for the stateless AI runtime loaded from environment / secret files.

Invariants enforced fail-closed at startup:
- ``AI_SHARED_SECRET`` (and optional ``AI_SHARED_SECRET_PREVIOUS`` for key
  rotation) must meet ``governed_metamodel.envelope.MIN_SECRET_BYTES``.
- Provider API keys must NEVER be present in this process's environment (they
  live strictly inside the config-only credential-injecting egress proxy).
- Proxy/server URLs, when set, must be HTTP(S) URLs with no embedded
  credentials, query string, or fragment.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

from governed_metamodel.envelope import MIN_SECRET_BYTES

from server.destinations import Destination, destinations

_REGION_IDENT = re.compile(r"^[a-z][a-z0-9_]{0,31}$")

# Provider API keys belong strictly in the egress proxy, never in the AI runtime.
FORBIDDEN_KEY_ENV_VARS: tuple[str, ...] = (
    "AI_PROVIDER_API_KEY",
    "MISTRAL_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GEMINI_API_KEY",
    "GOOGLE_API_KEY",
    "OPENROUTER_API_KEY",
)


class SettingsError(ValueError):
    """A setting is missing, unsafe, or out of range. The server refuses to start."""


def _int(env: Mapping[str, str], name: str, default: int, low: int, high: int) -> int:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = int(raw.strip())
    except ValueError:
        raise SettingsError(f"{name} must be a whole number") from None
    if not low <= value <= high:
        raise SettingsError(f"{name} must be between {low} and {high}")
    return value


def _float(env: Mapping[str, str], name: str, default: float, low: float, high: float) -> float:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        value = float(raw.strip())
    except ValueError:
        raise SettingsError(f"{name} must be a number") from None
    if not low <= value <= high:
        raise SettingsError(f"{name} must be between {low} and {high}")
    return value


def _bool(env: Mapping[str, str], name: str, default: bool = False) -> bool:
    raw = env.get(name)
    if raw is None or raw.strip() == "":
        return default
    lowered = raw.strip().lower()
    if lowered in ("1", "true", "yes", "on"):
        return True
    if lowered in ("0", "false", "no", "off"):
        return False
    raise SettingsError(f"{name} must be true/false or 1/0")


def _list(env: Mapping[str, str], name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = env.get(name)
    if not raw or not raw.strip():
        return default
    items = tuple(item.strip() for item in raw.split(",") if item.strip())
    return items or default


@dataclass(frozen=True)
class Settings:
    """Validated runtime settings for the stateless server-proxied AI service."""

    secrets: tuple[str, ...]
    host: str = "127.0.0.1"
    port: int = 8003
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost")
    region: str = "strict_default"
    routes: tuple[Destination, ...] = ()

    regional_timeout_seconds: float = 20.0
    regional_max_tokens: int = 1024
    regional_temperature: float = 0.3
    budget_disabled: bool = False
    monthly_request_cap: int = 10_000
    max_body_bytes: int = 65_536
    max_connections: int = 32
    max_clock_skew: int = 10

    def __post_init__(self) -> None:
        if not self.routes:
            object.__setattr__(self, "routes", destinations({}, self.region))

    @property
    def local_backend_id(self) -> str:
        return self.routes[0].id

    @property
    def regional_backend_id(self) -> str:
        return self.routes[1].id

    @property
    def non_regional_backend_id(self) -> str:
        return self.routes[2].id

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        source = os.environ if env is None else env

        for forbidden in FORBIDDEN_KEY_ENV_VARS:
            if source.get(forbidden, "").strip():
                raise SettingsError(
                    f"{forbidden} must not be set in the AI runtime; provider API keys belong "
                    "exclusively in the egress proxy"
                )

        current = source.get("AI_SHARED_SECRET", "").strip()
        previous = source.get("AI_SHARED_SECRET_PREVIOUS", "").strip()
        if not current:
            raise SettingsError("AI_SHARED_SECRET is not set")
        secrets = tuple(s for s in (current, previous) if s)
        for secret in secrets:
            if len(secret.encode("utf-8")) < MIN_SECRET_BYTES:
                raise SettingsError(f"Shared secrets must be at least {MIN_SECRET_BYTES} bytes")

        region = source.get("AI_REGION", "strict_default").strip().lower()
        if not _REGION_IDENT.match(region):
            raise SettingsError("AI_REGION must match ^[a-z][a-z0-9_]{0,31}$ (e.g. 'strict_default', 'eu')")

        try:
            routes = destinations(source, region)
        except ValueError as exc:
            raise SettingsError(str(exc)) from exc

        return cls(
            secrets=secrets,
            host=source.get("AI_HOST", "127.0.0.1").strip() or "127.0.0.1",
            port=_int(source, "AI_PORT", 8003, 1024, 65535),
            allowed_hosts=_list(source, "AI_ALLOWED_HOSTS", ("127.0.0.1", "localhost")),
            region=region,
            routes=routes,
            regional_timeout_seconds=_float(source, "AI_REGIONAL_TIMEOUT_SECONDS", 20.0, 1.0, 24.0),
            regional_max_tokens=_int(source, "AI_REGIONAL_MAX_TOKENS", 1024, 64, 4096),
            regional_temperature=_float(source, "AI_REGIONAL_TEMPERATURE", 0.3, 0.0, 1.0),
            budget_disabled=_bool(source, "AI_BUDGET_DISABLED", False),
            monthly_request_cap=_int(source, "AI_MONTHLY_REQUEST_CAP", 10_000, 0, 10_000_000),
            max_body_bytes=_int(source, "AI_MAX_BODY_BYTES", 65_536, 4_096, 131_072),
            max_connections=_int(source, "AI_MAX_CONNECTIONS", 32, 1, 512),
            max_clock_skew=_int(source, "AI_MAX_CLOCK_SKEW", 10, 0, 60),
        )

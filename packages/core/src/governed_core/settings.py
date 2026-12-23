"""Runtime configuration for governed_core validated fail-closed at startup."""

from __future__ import annotations

import ipaddress
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

_EDITION_RE = re.compile(r"^[a-z][a-z0-9_]{0,30}$")
_CIDR_SPLIT = re.compile(r"[,\s]+")
SameSiteMode = Literal["strict", "lax"]


def _parse_networks(raw: str, env_name: str) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    nets: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for token in filter(None, _CIDR_SPLIT.split(raw.strip())):
        try:
            nets.append(ipaddress.ip_network(token, strict=False))
        except ValueError as exc:
            raise ValueError(f"{env_name} contains invalid IP/CIDR {token!r}") from exc
    return tuple(nets)


@dataclass(frozen=True)
class Settings:
    """Validated platform settings."""

    edition: str
    region: str = "strict_default"
    client_dir: Path | None = None
    cookie_secure: bool = False
    cookie_samesite: SameSiteMode = "strict"
    allowed_hosts: tuple[str, ...] = ("127.0.0.1", "localhost")
    trusted_proxies: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()
    group_create_allow_cidrs: tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...] = ()
    csrf_header_value: str = "governed-app"
    max_body_bytes: int = 131_072

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        src = os.environ if env is None else env

        edition = src.get("EDITION", "").strip()
        if not edition or not _EDITION_RE.match(edition):
            raise ValueError("EDITION must be set to a lowercase edition slug (e.g. 'starter')")

        region = src.get("REGION", "strict_default").strip() or "strict_default"
        cookie_secure = src.get("APP_COOKIE_SECURE", "0").strip() == "1"

        raw_samesite = (src.get("APP_COOKIE_SAMESITE", "strict").strip() or "strict").lower()
        if raw_samesite not in ("strict", "lax"):
            raise ValueError("APP_COOKIE_SAMESITE must be 'strict' or 'lax'")
        cookie_samesite: SameSiteMode = "lax" if raw_samesite == "lax" else "strict"

        raw_hosts = src.get("APP_ALLOWED_HOSTS", "").strip()
        if raw_hosts:
            hosts = tuple(h.strip() for h in raw_hosts.split(",") if h.strip())
            if "*" in hosts:
                raise ValueError("APP_ALLOWED_HOSTS must not contain wildcard '*'")
        elif cookie_secure:
            raise ValueError("APP_ALLOWED_HOSTS is required when APP_COOKIE_SECURE=1")
        else:
            hosts = ("127.0.0.1", "localhost")

        raw_client = src.get("APP_CLIENT_DIR", "").strip()
        client_dir = Path(raw_client) if raw_client else None
        if client_dir is not None and not client_dir.is_absolute():
            raise ValueError("APP_CLIENT_DIR must be an absolute path")

        csrf_val = src.get("APP_CSRF_HEADER_VALUE", "governed-app").strip() or "governed-app"

        raw_max_body = src.get("APP_MAX_BODY_BYTES", "131072").strip() or "131072"
        try:
            max_body_bytes = int(raw_max_body)
        except ValueError as exc:
            raise ValueError("APP_MAX_BODY_BYTES must be an integer") from exc
        if not (4096 <= max_body_bytes <= 10_485_760):
            raise ValueError("APP_MAX_BODY_BYTES must be between 4096 and 10485760")

        return cls(
            edition=edition,
            region=region,
            client_dir=client_dir,
            cookie_secure=cookie_secure,
            cookie_samesite=cookie_samesite,
            allowed_hosts=hosts,
            trusted_proxies=_parse_networks(src.get("APP_TRUSTED_PROXIES", ""), "APP_TRUSTED_PROXIES"),
            group_create_allow_cidrs=_parse_networks(
                src.get("APP_GROUP_CREATE_ALLOW_CIDRS", ""), "APP_GROUP_CREATE_ALLOW_CIDRS"
            ),
            csrf_header_value=csrf_val,
            max_body_bytes=max_body_bytes,
        )

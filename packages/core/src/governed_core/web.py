"""HTTP error helpers, fail-closed trusted-proxy client IP extraction, and cookie utilities."""

from __future__ import annotations

import ipaddress
from collections.abc import Sequence
from typing import Literal

from fastapi import Request, Response


class ApiError(Exception):
    """Structured API error converted to ``{"error": {"code", "message"}}``."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        headers: dict[str, str] | None = None,
        audit_reason: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message
        self.headers = headers or {}
        self.audit_reason = audit_reason


def error_body(code: str, message: str) -> dict[str, dict[str, str]]:
    return {"error": {"code": code, "message": message}}


def not_found(what: str = "Resource") -> ApiError:
    return ApiError(404, "not_found", f"{what} not found")


def too_many_tries(retry_after: int, message: str = "Too many requests; please try again later") -> ApiError:
    return ApiError(429, "too_many_requests", message, headers={"Retry-After": str(max(1, retry_after))})


def _normalize_ip(raw: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    try:
        addr = ipaddress.ip_address(raw.strip())
    except ValueError:
        return None
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return addr.ipv4_mapped
    return addr


def resolve_client_ip(
    direct_ip: str | None,
    xff_headers: Sequence[str],
    trusted_proxies: Sequence[ipaddress.IPv4Network | ipaddress.IPv6Network],
) -> str:
    """Resolve real client IP by walking X-Forwarded-For right-to-left outside trusted proxies.

    Fails closed to ``direct_ip`` on any malformed XFF hop encountered while walking
    backward or if every XFF hop belongs to ``trusted_proxies``.
    """
    direct = _normalize_ip(direct_ip or "")
    if direct is None:
        return "0.0.0.0"  # nosec B104
    if not trusted_proxies or not any(direct in net for net in trusted_proxies):
        return str(direct)

    raw_parts = [part.strip() for header in xff_headers for part in header.split(",")]
    if not raw_parts or all(not p for p in raw_parts):
        return str(direct)

    for raw_hop in reversed(raw_parts):
        parsed = _normalize_ip(raw_hop)
        if parsed is None:
            return str(direct)
        if not any(parsed in net for net in trusted_proxies):
            return str(parsed)
    return str(direct)


def client_ip(request: Request) -> str:
    direct = request.client.host if request.client else None
    settings = getattr(request.app.state, "settings", None)
    proxies = settings.trusted_proxies if settings else ()
    return resolve_client_ip(direct, request.headers.getlist("x-forwarded-for"), proxies)


def cookie_secure(request: Request) -> bool:
    settings = getattr(request.app.state, "settings", None)
    return bool(settings and settings.cookie_secure)


def cookie_samesite(request: Request) -> Literal["strict", "lax"]:
    settings = getattr(request.app.state, "settings", None)
    if settings and settings.cookie_samesite == "lax":
        return "lax"
    return "strict"


def clear_cookie(
    response: Response,
    name: str,
    *,
    secure: bool,
    samesite: Literal["strict", "lax"] = "strict",
) -> None:
    response.delete_cookie(name, path="/", secure=secure, httponly=True, samesite=samesite)

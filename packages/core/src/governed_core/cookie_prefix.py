"""ASGI middleware enforcing ``__Host-`` cookie prefixes over HTTPS to block subdomain cookie tossing."""

from __future__ import annotations

from typing import Any

COOKIE_PREFIX = "app_"
HOST_PREFIX = "__Host-"


def _valid_host_cookie_attrs(set_cookie_header: str) -> bool:
    """Verify semicolon-delimited Set-Cookie attributes satisfy RFC 6265bis __Host- rules."""
    segments = [seg.strip() for seg in set_cookie_header.split(";")]
    if len(segments) < 2:
        return False
    attrs = [seg.lower() for seg in segments[1:] if seg]
    has_secure = "secure" in attrs
    has_root_path = any(
        a.startswith("path=") and a.split("=", 1)[1].strip() == "/"
        for a in attrs
    )
    has_domain = any(a == "domain" or a.startswith("domain=") for a in attrs)
    return has_secure and has_root_path and not has_domain


class CookiePrefixes:
    """Rewrite outgoing ``app_*`` cookies to ``__Host-app_*`` and strip/deduplicate incoming cookies."""

    def __init__(self, app: Any, *, enabled: bool) -> None:
        self.app = app
        self.enabled = enabled

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if not self.enabled or scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        new_headers: list[tuple[bytes, bytes]] = []
        seen_app: set[str] = set()
        for name, value in scope.get("headers", []):
            if name.lower() == b"cookie":
                filtered: list[str] = []
                for part in value.decode("latin-1").split(";"):
                    item = part.strip()
                    if not item or "=" not in item:
                        continue
                    ck, cv = item.split("=", 1)
                    ck = ck.strip()
                    if ck.startswith(HOST_PREFIX + COOKIE_PREFIX):
                        bare = ck[len(HOST_PREFIX) :]
                        if bare in seen_app:
                            continue
                        seen_app.add(bare)
                        filtered.append(f"{bare}={cv}")
                    elif ck.startswith(COOKIE_PREFIX) or ck.startswith("__Secure-" + COOKIE_PREFIX):
                        continue
                    else:
                        filtered.append(item)
                if filtered:
                    new_headers.append((name, "; ".join(filtered).encode("latin-1")))
            else:
                new_headers.append((name, value))
        scope = {**scope, "headers": new_headers}

        async def send_wrapper(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                out_headers: list[tuple[bytes, bytes]] = []
                for name, value in message.get("headers", []):
                    if name.lower() == b"set-cookie":
                        text = value.decode("latin-1")
                        cookie_name = text.split("=", 1)[0].strip()
                        if cookie_name.startswith(COOKIE_PREFIX):
                            if not _valid_host_cookie_attrs(text):
                                raise ValueError(f"__Host- cookie invariant violated: {cookie_name}")
                            text = HOST_PREFIX + text.lstrip()
                            value = text.encode("latin-1")
                    out_headers.append((name, value))
                message = {**message, "headers": out_headers}
            await send(message)

        await self.app(scope, receive, send_wrapper)

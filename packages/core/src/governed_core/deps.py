"""Authentication, session lifecycle, and FastAPI dependency guards (Seam A).

Sessions are deliberately decoupled from *how* a member proved their identity
(scrypt2 passphrase, OIDC/PKCE provider, or an optional shared-device/PIN adapter).
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, Request, Response

from governed_core import crypto, db, registry, roles, rules, web

SESSION_COOKIE = "app_session"


def start_session(
    response: Response,
    request: Request,
    *,
    group_id: UUID,
    member_id: UUID,
    conn: Any = None,
) -> str:
    """Mint a high-entropy session token, replace any incoming session cookie, and set HttpOnly cookie."""
    prior_raw = request.cookies.get(SESSION_COOKIE)
    raw_token = secrets.token_urlsafe(32)
    token_hash = crypto.hash_token(raw_token)
    now = datetime.now(UTC)
    expires = now + timedelta(seconds=rules.SESSION_TTL_SECONDS)
    with db.connect(conn=conn) as c:
        if prior_raw:
            c.execute(
                "DELETE FROM sessions WHERE expires_at <= %s OR token_hash = %s",
                (now, crypto.hash_token(prior_raw)),
            )
        else:
            c.execute("DELETE FROM sessions WHERE expires_at <= %s", (now,))
        c.execute(
            """
            INSERT INTO sessions (group_id, member_id, token_hash, created_at, last_seen, expires_at)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (group_id, member_id, token_hash, now, now, expires),
        )
    response.set_cookie(
        SESSION_COOKIE,
        raw_token,
        max_age=rules.SESSION_TTL_SECONDS,
        httponly=True,
        secure=web.cookie_secure(request),
        samesite=web.cookie_samesite(request),
        path="/",
    )
    return raw_token


def end_session(request: Request, response: Response, *, conn: Any = None) -> None:
    raw = request.cookies.get(SESSION_COOKIE)
    if raw:
        with db.connect(conn=conn) as c:
            c.execute("DELETE FROM sessions WHERE token_hash = %s", (crypto.hash_token(raw),))
    web.clear_cookie(
        response,
        SESSION_COOKIE,
        secure=web.cookie_secure(request),
        samesite=web.cookie_samesite(request),
    )


def _clear_session_headers(request: Request) -> dict[str, str]:
    tmp = Response()
    web.clear_cookie(
        tmp,
        SESSION_COOKIE,
        secure=web.cookie_secure(request),
        samesite=web.cookie_samesite(request),
    )
    set_cookie = tmp.headers.get("set-cookie")
    return {"Set-Cookie": set_cookie} if set_cookie else {}


def current_member(request: Request) -> dict[str, Any]:
    """Resolve authenticated member from session cookie under PostgreSQL FORCE RLS."""
    raw = request.cookies.get(SESSION_COOKIE)
    if not raw:
        raise web.ApiError(401, "not_signed_in", "Sign in required")
    token_hash = crypto.hash_token(raw)
    now = datetime.now(UTC)
    expired = False

    with db.connect() as c:
        sess = c.execute(
            "SELECT id, group_id, member_id, last_seen, expires_at FROM sessions WHERE token_hash = %s",
            (token_hash,),
        ).fetchone()
        if not sess:
            raise web.ApiError(401, "not_signed_in", "Session is invalid or expired")
        if sess["expires_at"] <= now or (now - sess["last_seen"]).total_seconds() > rules.SESSION_IDLE_SECONDS:
            c.execute("DELETE FROM sessions WHERE id = %s", (sess["id"],))
            expired = True
        else:
            if (now - sess["last_seen"]).total_seconds() >= 60:
                c.execute("UPDATE sessions SET last_seen = %s WHERE id = %s", (now, sess["id"]))
            db.scope_to(c, sess["group_id"])
            row = c.execute(
                """
                SELECT id, group_id, username, display_name, role, removed_at, created_at
                FROM members WHERE id = %s
                """,
                (sess["member_id"],),
            ).fetchone()
            if not row or row["removed_at"] is not None:
                c.execute("DELETE FROM sessions WHERE id = %s", (sess["id"],))
                expired = True
            else:
                member = db.unseal_row("members", row)
                group = c.execute(
                    "SELECT id, group_type, name FROM groups WHERE id = %s",
                    (sess["group_id"],),
                ).fetchone()
                member["group_name"] = (
                    db.unseal("groups", "name", group["name"], group["id"], group["id"]) if group else ""
                )
                member["group_type"] = group["group_type"] if group else ""

    if expired:
        raise web.ApiError(
            401,
            "session_expired",
            "Session expired; please sign in again",
            headers=_clear_session_headers(request),
        )
    return member


Me = Annotated[dict[str, Any], Depends(current_member)]


def require(permission: str):
    """Dependency factory enforcing an M2/edition permission."""
    def _check(me: Me) -> dict[str, Any]:
        if not roles.can(me, permission):
            raise web.ApiError(403, "not_allowed", f"Permission {permission!r} is required")
        return me

    return _check


def require_non_managed(me: Me) -> dict[str, Any]:
    if roles.is_managed(me):
        raise web.ApiError(403, "managed_role_forbidden", "Managed accounts cannot access this endpoint")
    return me


NonManaged = Annotated[dict[str, Any], Depends(require_non_managed)]


def me_out(me: dict[str, Any], switches: dict[str, bool], conn: Any) -> dict[str, Any]:
    ed = registry.edition()
    base = {
        "id": str(me["id"]),
        "group_id": str(me["group_id"]),
        "group_name": me.get("group_name", ""),
        "group_type": me.get("group_type", ed.group_type),
        "username": me["username"],
        "display_name": me["display_name"],
        "role": me["role"],
        "role_category": roles.category_of(me["role"]),
        "permissions": sorted(roles.permissions_of(me["role"])),
        "switches": switches,
    }
    if ed.me_fields:
        extra = ed.me_fields(me, switches, conn)
        if clash := base.keys() & extra.keys():
            raise RuntimeError(f"Edition me_fields collided with core fields: {sorted(clash)}")
        base.update(extra)
    return base

"""Core workspace, member, session, and feature-switch HTTP routes."""

from __future__ import annotations

import ipaddress
from uuid import UUID

from fastapi import APIRouter, Depends, Request, Response

from governed_core import db, deps, limits, registry, roles, schemas, web
from governed_core.groups import db as groups_db

router = APIRouter()


def _require_passphrase_auth() -> None:
    if not registry.edition().passphrase_auth_enabled:
        raise web.ApiError(403, "passphrase_auth_disabled", "Built-in passphrase authentication is disabled")


def _check_group_create_allowed(request: Request) -> None:
    settings = request.app.state.settings
    if not settings.group_create_allow_cidrs:
        return
    ip = ipaddress.ip_address(web.client_ip(request))
    if not any(ip in net for net in settings.group_create_allow_cidrs):
        raise web.ApiError(403, "group_create_closed", "Creating a workspace is restricted on this host")


@router.post("/groups", status_code=201)
def create_group(body: schemas.CreateGroupIn, request: Request, response: Response) -> dict:
    _require_passphrase_auth()
    _check_group_create_allowed(request)
    if wait := limits.hit_rate("create_group", web.client_ip(request), limit=10, window_seconds=3600):
        raise web.too_many_tries(wait)
    gid, owner = groups_db.create_group_with_owner(
        group_name=body.group_name,
        owner_username=body.owner_username,
        owner_display_name=body.owner_display_name,
        passphrase=body.passphrase,
    )
    deps.start_session(response, request, group_id=gid, member_id=owner["id"])
    return {
        "group_id": str(gid),
        "owner": {"id": str(owner["id"]), "username": owner["username"], "role": owner["role"]},
    }


@router.post("/session")
def sign_in(body: schemas.LoginIn, request: Request, response: Response) -> dict:
    _require_passphrase_auth()
    try:
        gid = UUID(body.group_id)
    except ValueError:
        raise web.ApiError(400, "invalid_group_id", "Invalid workspace ID") from None

    ip = web.client_ip(request)
    uname = body.username.lower()
    lock_key = f"{gid}:{uname}:{ip}"

    if wait := limits.check_locked("login", lock_key):
        raise web.too_many_tries(wait, "Too many failed sign-in attempts")
    if wait := limits.hit_rate("login_ip", ip, limit=30, window_seconds=600):
        raise web.too_many_tries(wait)
    if wait := limits.hit_rate("login_acct", f"{gid}:{uname}", limit=30, window_seconds=600):
        raise web.too_many_tries(wait)

    member = groups_db.authenticate_member(gid, body.username, body.passphrase)
    if member is None:
        wait = limits.try_attempt("login", lock_key)
        if wait:
            raise web.too_many_tries(wait, "Too many failed sign-in attempts")
        raise web.ApiError(401, "invalid_credentials", "Invalid username or passphrase")
    limits.clear_attempts("login", lock_key)
    deps.start_session(response, request, group_id=gid, member_id=member["id"])
    with db.connect(gid) as c:
        switches = groups_db.list_settings(gid, conn=c)
        return deps.me_out(member, switches, c)


@router.delete("/session", status_code=204)
def sign_out(request: Request, response: Response) -> Response:
    deps.end_session(request, response)
    response.status_code = 204
    return response


@router.get("/me")
def get_me(me: deps.Me) -> dict:
    with db.connect(me["group_id"]) as c:
        switches = groups_db.list_settings(me["group_id"], conn=c)
        return deps.me_out(me, switches, c)


@router.get("/members")
def list_members(me: deps.Me) -> dict:
    roster_perm = registry.edition().roster_permission
    if roster_perm is not None and not roles.can(me, roster_perm):
        raise web.ApiError(403, "not_allowed", f"Permission {roster_perm!r} is required")
    members = groups_db.list_members(me["group_id"])
    return {
        "members": [
            {
                "id": str(m["id"]),
                "username": m["username"],
                "display_name": m["display_name"],
                "role": m["role"],
                "role_category": roles.category_of(m["role"]),
            }
            for m in members
        ]
    }


@router.post("/members", status_code=201)
def add_member(body: schemas.AddMemberIn, me: dict = Depends(deps.require("manage_members"))) -> dict:
    if wait := limits.hit_rate("add_member", str(me["id"]), limit=30, window_seconds=60):
        raise web.too_many_tries(wait)
    try:
        created = groups_db.add_member(
            me["group_id"],
            username=body.username,
            display_name=body.display_name,
            role_name=body.role,
            passphrase=body.passphrase,
            actor_id=me["id"],
        )
    except ValueError as exc:
        code = str(exc)
        if code in ("member_limit_reached", "managed_limit_reached"):
            raise web.ApiError(409, code, "Workspace member cap reached") from None
        if code == "passphrase_required":
            raise web.ApiError(422, code, "Passphrase is required for new members") from None
        raise web.ApiError(400, "invalid_role", str(exc)) from None
    except Exception as exc:
        from psycopg.errors import UniqueViolation

        if isinstance(exc, UniqueViolation):
            raise web.ApiError(409, "username_taken", "Username already exists in this workspace") from None
        raise
    return {
        "id": str(created["id"]),
        "username": created["username"],
        "display_name": created["display_name"],
        "role": created["role"],
        "role_category": roles.category_of(created["role"]),
    }


@router.delete("/members/{member_id}", status_code=204)
def remove_member(member_id: UUID, me: dict = Depends(deps.require("remove_members"))) -> Response:
    if member_id == me["id"]:
        raise web.ApiError(409, "cannot_remove_self", "Members cannot remove themselves")
    ok = groups_db.soft_remove_member(me["group_id"], member_id, me["id"])
    if not ok:
        raise web.not_found("Member")
    return Response(status_code=204)


@router.post("/members/{member_id}/restore")
def restore_member(member_id: UUID, me: dict = Depends(deps.require("undo_deletions"))) -> dict:
    try:
        restored = groups_db.restore_member(me["group_id"], member_id, me["id"])
    except ValueError as exc:
        code = str(exc)
        if code in ("member_limit_reached", "managed_limit_reached"):
            raise web.ApiError(409, code, "Workspace member cap reached") from None
        raise
    if not restored:
        raise web.not_found("Removed member")
    return {"restored": str(member_id)}


@router.put("/settings")
def update_settings(body: schemas.UpdateSettingsIn, me: dict = Depends(deps.require("manage_settings"))) -> dict:
    allowed = {sw.setting for sw in registry.edition().switches}
    if unknown := set(body.switches) - allowed:
        raise web.ApiError(400, "unknown_switch", f"Unknown switch(es): {', '.join(sorted(unknown))}")
    switches = groups_db.set_settings(me["group_id"], body.switches, actor_id=me["id"])
    return {"switches": switches}

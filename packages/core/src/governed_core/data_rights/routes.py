"""Data-rights HTTP routes: live /privacy, 2-step GDPR export, trash restore, and workspace deletion."""

from __future__ import annotations

import secrets
from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from fastapi import APIRouter, Body, Depends, Request, Response

from governed_core import catalogue, crypto, deps, limits, regions, registry, rules, schemas, tokens, web
from governed_core.data_rights import export as export_mod
from governed_core.data_rights import trash as trash_mod
from governed_core.groups import db as groups_db

EXPORT_COOKIE = "app_export_token"

router = APIRouter()


def _verify_sensitive_reauth(me: dict[str, Any], body: schemas.ConfirmPassphraseIn | None) -> None:
    """Require passphrase step-up re-authentication when passphrase_auth_enabled is True."""
    if not registry.edition().passphrase_auth_enabled:
        return
    lock_key = f"{me['group_id']}:{me['id']}"
    if wait := limits.check_locked("reauth", lock_key):
        raise web.too_many_tries(wait, "Too many failed confirmation attempts")
    if body is None or not body.passphrase:
        raise web.ApiError(401, "reauth_required", "Confirm your passphrase to continue")
    if not groups_db.verify_member_passphrase(me["group_id"], me["id"], body.passphrase):
        if wait := limits.try_attempt("reauth", lock_key):
            raise web.too_many_tries(wait, "Too many failed confirmation attempts")
        raise web.ApiError(401, "invalid_credentials", "Invalid passphrase")
    limits.clear_attempts("reauth", lock_key)


def _clear_export_cookie_headers(request: Request) -> dict[str, str]:
    tmp = Response()
    web.clear_cookie(
        tmp,
        EXPORT_COOKIE,
        secure=web.cookie_secure(request),
        samesite=web.cookie_samesite(request),
    )
    set_cookie = tmp.headers.get("set-cookie")
    return {"Set-Cookie": set_cookie} if set_cookie else {}


@router.get("/privacy")
def privacy_disclosure() -> dict:
    """Live machine- and human-readable privacy catalog derived straight from Catalogue."""
    return {
        "tables": [
            {
                "name": name,
                "scope": spec.scope,
                "purpose": spec.purpose,
                "encrypted_columns": sorted(spec.encrypted.keys()),
                "exportable": spec.export,
                "retention": f"{regions.active().activity_log_kept_days} days" if name == "activity_log" else spec.kept,
            }
            for name, spec in sorted(catalogue.TABLES.items())
        ]
    }


@router.post("/group/export")
def request_export(
    request: Request,
    response: Response,
    body: schemas.ConfirmPassphraseIn | None = Body(default=None),
    me: dict = Depends(deps.require("export_data")),
    scope: Literal["workspace", "activity"] = "workspace",
) -> dict:
    _verify_sensitive_reauth(me, body)
    if wait := limits.hit_rate("export", str(me["id"]), limit=6, window_seconds=3600):
        raise web.too_many_tries(wait)
    # Hash the scope together with the random value to bind it to this single-use cookie.
    raw = f"{scope}.{secrets.token_urlsafe(32)}"
    tokens.store_token(
        "export_tokens",
        {"token_hash": crypto.hash_token(raw), "group_id": me["group_id"], "member_id": me["id"]},
        seconds=rules.EXPORT_TOKEN_SECONDS,
    )
    response.set_cookie(
        EXPORT_COOKIE,
        raw,
        max_age=rules.EXPORT_TOKEN_SECONDS,
        httponly=True,
        secure=web.cookie_secure(request),
        samesite=web.cookie_samesite(request),
        path="/",
    )
    return {"download_url": "/api/v1/group/export/download", "expires_in": rules.EXPORT_TOKEN_SECONDS, "scope": scope}


@router.get("/group/export/download")
def download_export(request: Request, me: dict = Depends(deps.require("export_data"))) -> Response:
    raw = request.cookies.get(EXPORT_COOKIE)
    if not raw:
        raise web.ApiError(403, "missing_export_token", "Request an export first")
    consumed = tokens.take_token(
        "export_tokens",
        ("group_id", "member_id"),
        {"token_hash": crypto.hash_token(raw)},
    )
    if not consumed or consumed["group_id"] != me["group_id"] or consumed["member_id"] != me["id"]:
        raise web.ApiError(
            403,
            "invalid_export_token",
            "Export token is invalid or expired",
            headers=_clear_export_cookie_headers(request),
        )

    # A legacy token (no prefix) was issued for a full workspace download.
    scope = "activity" if raw.startswith("activity.") else "workspace"
    payload = export_mod.build_export_zip(me, activity_only=scope == "activity")
    groups_db.log_event(me["group_id"], me["id"], "data_exported", scope=scope)
    stamp = datetime.now(UTC).strftime("%Y-%m-%d")
    zip_resp = Response(
        content=payload,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{scope}-export-{stamp}.zip"',
            "Cache-Control": "no-store",
            "X-Export-Scope": scope,
        },
    )
    web.clear_cookie(
        zip_resp,
        EXPORT_COOKIE,
        secure=web.cookie_secure(request),
        samesite=web.cookie_samesite(request),
    )
    return zip_resp


@router.delete("/group", status_code=204)
def delete_workspace(
    request: Request,
    response: Response,
    body: schemas.ConfirmPassphraseIn | None = Body(default=None),
    me: dict = Depends(deps.require("delete_group")),
) -> Response:
    _verify_sensitive_reauth(me, body)
    groups_db.delete_group(me["group_id"])
    deps.end_session(request, response)
    response.status_code = 204
    return response


@router.get("/trash")
def list_trash(me: deps.NonManaged) -> dict:
    return {"items": trash_mod.list_trash(me)}


@router.post("/trash/{trash_id}/restore")
def restore_trash(trash_id: UUID, me: deps.NonManaged) -> dict:
    restored = trash_mod.restore_trash(me, trash_id)
    if not restored:
        raise web.not_found("Trash item")
    groups_db.log_event(me["group_id"], me["id"], f"{restored['kind']}_restored")
    return restored

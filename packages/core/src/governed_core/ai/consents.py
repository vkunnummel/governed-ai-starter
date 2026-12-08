"""Explicit revocable per-member AI consents derived dynamically from the active Edition."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter
from governed_metamodel.policy import ConsentRecord

from governed_core import db, deps, limits, registry, schemas, web
from governed_core.groups import db as groups_db

DEFAULT_SCOPES: frozenset[str] = frozenset({"ai_assistant", "ai_guardian"})

router = APIRouter()


def allowed_scopes() -> tuple[str, ...]:
    """Return all valid consent scopes for the active edition (defaults + capability scopes)."""
    extra = {cap.required_consent_scope for cap in registry.edition().ai_capabilities}
    return tuple(sorted(DEFAULT_SCOPES | extra))


def list_consents(group_id: UUID, member_id: UUID, *, conn: Any = None) -> list[dict[str, Any]]:
    scopes = allowed_scopes()
    with db.connect(group_id, conn=conn) as c:
        rows = c.execute(
            """
            SELECT scope, granted, allow_non_regional, policy_version, updated_at
            FROM ai_consents WHERE group_id = %s AND member_id = %s
            """,
            (group_id, member_id),
        ).fetchall()
    by_scope = {r["scope"]: r for r in rows}
    out: list[dict[str, Any]] = []
    for scope in scopes:
        row = by_scope.get(scope)
        if row:
            out.append({
                "scope": scope,
                "granted": bool(row["granted"]),
                "allow_non_regional": bool(row["granted"] and row["allow_non_regional"]),
                "policy_version": row["policy_version"],
                "updated_at": row["updated_at"].isoformat() if row["updated_at"] else None,
            })
        else:
            out.append({
                "scope": scope,
                "granted": False,
                "allow_non_regional": False,
                "policy_version": "1",
                "updated_at": None,
            })
    return out


def load_consents_for_scopes(
    group_id: UUID,
    subject_ids: Iterable[str],
    scopes: Iterable[str],
    *,
    conn: Any = None,
) -> list[ConsentRecord]:
    ids = [UUID(s) for s in subject_ids]
    scope_list = sorted(set(scopes))
    if not ids or not scope_list:
        return []
    with db.connect(group_id, conn=conn) as c:
        rows = c.execute(
            """
            SELECT ac.member_id, ac.scope, ac.granted, ac.allow_non_regional, ac.policy_version
            FROM ai_consents ac
            JOIN members m ON m.id = ac.member_id AND m.group_id = ac.group_id
            WHERE ac.group_id = %s AND ac.scope = ANY(%s) AND m.removed_at IS NULL
              AND ac.member_id = ANY(%s)
            """,
            (group_id, scope_list, ids),
        ).fetchall()
    return [
        ConsentRecord(
            subject_id=str(r["member_id"]),
            scope=r["scope"],
            granted=bool(r["granted"]),
            allow_non_regional=bool(r["granted"] and r["allow_non_regional"]),
            policy_version=r["policy_version"],
        )
        for r in rows
    ]


def load_consents_for_subjects(
    group_id: UUID,
    subject_ids: Iterable[str],
    scope: str,
    *,
    conn: Any = None,
) -> list[ConsentRecord]:
    return load_consents_for_scopes(group_id, subject_ids, (scope,), conn=conn)


def set_consent(
    group_id: UUID,
    member_id: UUID,
    *,
    scope: str,
    granted: bool,
    allow_non_regional: bool,
    policy_version: str = "1",
    conn: Any = None,
) -> dict[str, Any]:
    if scope not in allowed_scopes():
        raise web.ApiError(400, "unknown_consent_scope", f"Unknown AI consent scope: {scope!r}")
    effective_nr = bool(granted and allow_non_regional)
    now = datetime.now(UTC)
    with db.connect(group_id, conn=conn) as c:
        c.execute(
            """
            INSERT INTO ai_consents (group_id, member_id, scope, granted, allow_non_regional, policy_version, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s)
            ON CONFLICT (group_id, member_id, scope) DO UPDATE
            SET granted = EXCLUDED.granted,
                allow_non_regional = EXCLUDED.allow_non_regional,
                policy_version = EXCLUDED.policy_version,
                updated_at = EXCLUDED.updated_at
            """,
            (group_id, member_id, scope, bool(granted), effective_nr, policy_version, now),
        )
        groups_db.log_event(group_id, member_id, "ai_consent_updated", conn=c)
    return {
        "scope": scope,
        "granted": bool(granted),
        "allow_non_regional": effective_nr,
        "policy_version": policy_version,
        "updated_at": now.isoformat(),
    }


@router.get("/me/ai-consent")
def get_my_consents(me: deps.NonManaged) -> dict[str, Any]:
    return {"consents": list_consents(me["group_id"], me["id"])}


@router.put("/me/ai-consent")
def update_my_consent(body: schemas.UpdateAIConsentIn, me: deps.NonManaged) -> dict[str, Any]:
    if wait := limits.hit_rate("ai_consent", str(me["id"]), limit=30, window_seconds=60):
        raise web.too_many_tries(wait)
    return set_consent(
        me["group_id"],
        me["id"],
        scope=body.scope,
        granted=body.granted,
        allow_non_regional=body.allow_non_regional,
        policy_version=body.policy_version,
    )

"""Group, member, settings, and activity-log database operations under FORCE RLS."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from governed_core import db, registry, roles, rules

_dummy_scrypt: str | None = None


def _dummy_hash() -> str:
    global _dummy_scrypt
    if _dummy_scrypt is None:
        _dummy_scrypt = rules.hash_secret("governed-core-timing-equalizer")
    return _dummy_scrypt


def log_event(
    group_id: UUID, actor_id: UUID | None, event: str, *, conn: Any = None,
    event_id: UUID | None = None, request_id: str | None = None, policy_version: str | None = None,
    scope: str | None = None, enabled: bool | None = None, allow_non_regional: bool | None = None,
    backend_id: str | None = None, reason: str | None = None, basis_ids: list[UUID] | None = None,
    binding_hash: str | None = None,
) -> UUID:
    """Only server-selected metadata belongs here. Never append a request body or error message."""
    event_id = event_id or uuid.uuid4()
    with db.connect(group_id, conn=conn) as c:
        c.execute(
            """INSERT INTO activity_log
               (id, group_id, actor_id, event, request_id, policy_version, scope, enabled,
                allow_non_regional, backend_id, reason, basis_ids, binding_hash, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, clock_timestamp())""",
            (event_id, group_id, actor_id, event, request_id, policy_version, scope, enabled,
             allow_non_regional, backend_id, reason, basis_ids, binding_hash),
        )
    return event_id


def list_settings(group_id: UUID, *, conn: Any = None) -> dict[str, bool]:
    registered = {sw.setting: False for sw in registry.edition().switches}
    with db.connect(group_id, conn=conn) as c:
        rows = c.execute("SELECT key, value FROM group_settings WHERE group_id = %s", (group_id,)).fetchall()
    for row in rows:
        if row["key"] in registered:
            registered[row["key"]] = bool(row["value"])
    return registered


def get_setting(group_id: UUID, key: str, default: bool = False, *, conn: Any = None) -> bool:
    return list_settings(group_id, conn=conn).get(key, default)


def set_settings(group_id: UUID, updates: dict[str, bool], *, actor_id: UUID | None = None, conn: Any = None) -> dict[str, bool]:
    allowed = {sw.setting for sw in registry.edition().switches}
    unknown = set(updates) - allowed
    if unknown:
        raise ValueError(f"Unknown feature switch(es): {sorted(unknown)}")
    now = datetime.now(UTC)
    with db.connect(group_id, conn=conn) as c:
        for key, val in sorted(updates.items()):
            audit_id = uuid.uuid4()
            c.execute(
                """
                INSERT INTO group_settings (group_id, key, value, updated_at, audit_id)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (group_id, key) DO UPDATE
                SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at, audit_id = EXCLUDED.audit_id
                """,
                (group_id, key, bool(val), now, audit_id),
            )
            log_event(group_id, actor_id, "switch_updated", scope=key, enabled=bool(val), event_id=audit_id, conn=c)
        return list_settings(group_id, conn=c)


def create_group_with_owner(
    *,
    group_name: str,
    owner_username: str,
    owner_display_name: str,
    passphrase: str | None,
    conn: Any = None,
) -> tuple[UUID, dict[str, Any]]:
    gid = uuid.uuid4()
    mid = uuid.uuid4()
    ed = registry.edition()
    pw_hash = rules.hash_secret(passphrase) if passphrase is not None else None
    sealed_group = db.seal("groups", "name", group_name, gid, gid)
    sealed_owner = db.seal("members", "display_name", owner_display_name, gid, mid)

    with db.connect(gid, conn=conn) as c:
        c.execute(
            "INSERT INTO groups (id, group_type, name) VALUES (%s, %s, %s)",
            (gid, ed.group_type, sealed_group),
        )
        c.execute(
            "INSERT INTO tenant_index (group_id) VALUES (%s)",
            (gid,),
        )
        c.execute(
            """
            INSERT INTO members (id, group_id, username, display_name, role, passphrase_hash)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                mid,
                gid,
                owner_username.lower(),
                sealed_owner,
                ed.owner_role,
                pw_hash,
            ),
        )
        log_event(gid, mid, "group_created", conn=c)
        row = c.execute(
            "SELECT id, group_id, username, display_name, role, removed_at, created_at FROM members WHERE id = %s",
            (mid,),
        ).fetchone()
        return gid, db.unseal_row("members", row)


def list_members(group_id: UUID, *, include_removed: bool = False, conn: Any = None) -> list[dict[str, Any]]:
    query = (
        """
        SELECT id, group_id, username, display_name, role, removed_at, created_at
        FROM members WHERE group_id = %s ORDER BY created_at
        """
        if include_removed
        else """
        SELECT id, group_id, username, display_name, role, removed_at, created_at
        FROM members WHERE group_id = %s AND removed_at IS NULL ORDER BY created_at
        """
    )
    with db.connect(group_id, conn=conn) as c:
        rows = c.execute(query, (group_id,)).fetchall()
    return [db.unseal_row("members", r) for r in rows]


def add_member(
    group_id: UUID,
    *,
    username: str,
    display_name: str,
    role_name: str,
    passphrase: str | None,
    actor_id: UUID,
    conn: Any = None,
) -> dict[str, Any]:
    ed = registry.edition()
    if not roles.valid_role(role_name) or roles.is_owner(role_name):
        raise ValueError(f"Invalid member role: {role_name!r}")
    if ed.passphrase_auth_enabled and not passphrase:
        raise ValueError("passphrase_required")
    mid = uuid.uuid4()
    # Compute CPU-expensive scrypt2 outside the FOR UPDATE row-lock transaction.
    pw_hash = rules.hash_secret(passphrase) if passphrase is not None else None
    sealed_name = db.seal("members", "display_name", display_name, group_id, mid)

    with db.connect(group_id, conn=conn) as c:
        c.execute("SELECT id FROM groups WHERE id = %s FOR UPDATE", (group_id,))
        active = list_members(group_id, conn=c)
        if len(active) >= ed.limits.max_members:
            raise ValueError("member_limit_reached")
        if roles.is_managed(role_name) and sum(1 for m in active if roles.is_managed(m)) >= ed.limits.max_managed:
            raise ValueError("managed_limit_reached")
        c.execute(
            """
            INSERT INTO members (id, group_id, username, display_name, role, passphrase_hash)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (
                mid,
                group_id,
                username.lower(),
                sealed_name,
                role_name,
                pw_hash,
            ),
        )
        log_event(group_id, actor_id, "member_added", conn=c)
        row = c.execute(
            "SELECT id, group_id, username, display_name, role, removed_at, created_at FROM members WHERE id = %s",
            (mid,),
        ).fetchone()
        return db.unseal_row("members", row)


def authenticate_member(group_id: UUID, username: str, passphrase: str, *, conn: Any = None) -> dict[str, Any] | None:
    with db.connect(group_id, conn=conn) as c:
        row = c.execute(
            """
            SELECT id, group_id, username, display_name, role, passphrase_hash, removed_at, created_at
            FROM members WHERE group_id = %s AND username = %s AND removed_at IS NULL
            """,
            (group_id, username.lower()),
        ).fetchone()
    if row is None or not row["passphrase_hash"]:
        # Equalize scrypt2 work so unknown usernames cannot be enumerated via response timing.
        rules.verify_secret(passphrase, _dummy_hash())
        return None
    if not rules.verify_secret(passphrase, row["passphrase_hash"]):
        return None
    row.pop("passphrase_hash", None)
    return db.unseal_row("members", row)


def verify_member_passphrase(group_id: UUID, member_id: UUID, passphrase: str, *, conn: Any = None) -> bool:
    with db.connect(group_id, conn=conn) as c:
        row = c.execute(
            "SELECT passphrase_hash FROM members WHERE id = %s AND group_id = %s AND removed_at IS NULL",
            (member_id, group_id),
        ).fetchone()
    if row is None or not row["passphrase_hash"]:
        rules.verify_secret(passphrase, _dummy_hash())
        return False
    return rules.verify_secret(passphrase, row["passphrase_hash"])


def soft_remove_member(group_id: UUID, member_id: UUID, actor_id: UUID, *, conn: Any = None) -> bool:
    with db.connect(group_id, conn=conn) as c:
        row = c.execute(
            "SELECT id, role, removed_at FROM members WHERE id = %s AND group_id = %s FOR UPDATE",
            (member_id, group_id),
        ).fetchone()
        if not row or row["removed_at"] is not None or roles.is_owner(row["role"]):
            return False
        c.execute("UPDATE members SET removed_at = statement_timestamp() WHERE id = %s", (member_id,))
        c.execute("DELETE FROM sessions WHERE group_id = %s AND member_id = %s", (group_id, member_id))
        c.execute("DELETE FROM export_tokens WHERE group_id = %s AND member_id = %s", (group_id, member_id))
        removed = c.execute(
            """DELETE FROM ai_consents WHERE group_id = %s AND member_id = %s
               RETURNING scope, audit_id""", (group_id, member_id),
        ).fetchall()
        for row in removed:
            log_event(
                group_id, actor_id, "ai_consent_removed", scope=row["scope"], enabled=False,
                reason="member_removed", basis_ids=[row["audit_id"]] if row["audit_id"] else None, conn=c,
            )
        log_event(group_id, actor_id, "member_removed", conn=c)
        return True


def member_recovery_interval() -> str:
    """PostgreSQL adds months to the removal timestamp in UTC, clamping month ends."""
    months = registry.edition().member_recovery_months
    return f"{months} months" if months is not None else f"{rules.UNDO_DAYS} days"


def restore_member(group_id: UUID, member_id: UUID, actor_id: UUID, *, conn: Any = None) -> bool:
    ed = registry.edition()
    with db.connect(group_id, conn=conn) as c:
        c.execute("SELECT id FROM groups WHERE id = %s FOR UPDATE", (group_id,))
        row = c.execute(
            """SELECT id, role FROM members WHERE id = %s AND group_id = %s
               AND removed_at + %s::interval > statement_timestamp() FOR UPDATE""",
            (member_id, group_id, member_recovery_interval()),
        ).fetchone()
        if not row:
            return False
        active = list_members(group_id, conn=c)
        if len(active) >= ed.limits.max_members:
            raise ValueError("member_limit_reached")
        if roles.is_managed(row["role"]) and sum(1 for m in active if roles.is_managed(m)) >= ed.limits.max_managed:
            raise ValueError("managed_limit_reached")
        c.execute("UPDATE members SET removed_at = NULL WHERE id = %s", (member_id,))
        log_event(group_id, actor_id, "member_restored", conn=c)
        return True


def purge_removed_members(group_id: UUID, *, conn: Any = None) -> int:
    """Purge eligible members, leaving any pending edition work intact."""
    prepare = registry.edition().prepare_member_purge
    with db.connect(group_id, conn=conn) as c:
        candidates = c.execute(
            """SELECT id FROM members WHERE group_id = %s
               AND removed_at + %s::interval <= statement_timestamp()
               ORDER BY id FOR UPDATE""",
            (group_id, member_recovery_interval()),
        ).fetchall()
        due = [row["id"] for row in candidates]
        if not due:
            return 0
        deferred = prepare(group_id, due, c) if prepare else set()
        eligible = [mid for mid in due if mid not in deferred]
        if not eligible:
            return 0
        return c.execute(
            "DELETE FROM members WHERE group_id = %s AND id = ANY(%s) AND removed_at IS NOT NULL",
            (group_id, eligible),
        ).rowcount


def delete_group(group_id: UUID, *, conn: Any = None) -> None:
    with db.connect(group_id, conn=conn) as c:
        c.execute("DELETE FROM sessions WHERE group_id = %s", (group_id,))
        c.execute("DELETE FROM export_tokens WHERE group_id = %s", (group_id,))
        c.execute("DELETE FROM groups WHERE id = %s", (group_id,))

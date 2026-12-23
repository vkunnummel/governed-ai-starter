"""Encrypted 7-day undo trash for edition-registered TrashKinds."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

from governed_core import db, registry, roles, rules, web


def _trash_json_default(value: Any) -> str:
    if isinstance(value, (bytes, bytearray, memoryview)):
        return "\\x" + bytes(value).hex()
    if isinstance(value, UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    raise TypeError(f"Trash snapshot contains non-JSON-serializable type: {type(value).__name__}")


def put_in_trash(
    group_id: UUID,
    *,
    kind: str,
    label: str,
    deleted_by: UUID,
    rows_by_table: dict[str, list[dict[str, Any]]],
    conn: Any = None,
) -> UUID:
    """Seal deleted rows as encrypted JSON into the 7-day trash table under item and byte budgets."""
    spec = registry.edition().trash_kinds.get(kind)
    if spec is None:
        raise ValueError(f"Unregistered trash kind: {kind!r}")
    unknown_tables = set(rows_by_table) - set(spec.tables)
    if unknown_tables:
        raise ValueError(f"Trash snapshot contains unregistered table(s) for {kind!r}: {sorted(unknown_tables)}")

    tid = uuid.uuid4()
    now = datetime.now(UTC)
    purge_after = now + timedelta(days=rules.UNDO_DAYS)
    payload_bytes = json.dumps(rows_by_table, default=_trash_json_default).encode("utf-8")
    sealed_label = db.seal("trash", "label", label[:120], group_id, tid)
    sealed_payload = db.seal("trash", "payload", payload_bytes, group_id, tid)
    if sealed_payload is None or len(sealed_payload) > rules.MAX_TRASH_BYTES:
        raise ValueError("trash_item_too_large")

    with db.connect(group_id, conn=conn) as c:
        c.execute("SELECT id FROM groups WHERE id = %s FOR UPDATE", (group_id,))
        c.execute(
            """
            INSERT INTO trash (id, group_id, kind, label, payload, deleted_by, deleted_at, purge_after)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (tid, group_id, kind, sealed_label, sealed_payload, deleted_by, now, purge_after),
        )
        # Keep group trash bounded by both MAX_TRASH_ITEMS and MAX_TRASH_BYTES (evicting oldest entries).
        c.execute(
            """
            DELETE FROM trash WHERE id IN (
                SELECT id FROM (
                    SELECT id,
                           row_number() OVER (ORDER BY deleted_at DESC, id) AS rn,
                           SUM(octet_length(payload)) OVER (ORDER BY deleted_at DESC, id) AS running_bytes
                    FROM trash
                    WHERE group_id = %s
                ) ranked
                WHERE ranked.id <> %s
                  AND (ranked.rn > %s OR ranked.running_bytes > %s)
            )
            """,
            (group_id, tid, rules.MAX_TRASH_ITEMS, rules.MAX_TRASH_BYTES),
        )
    return tid


def _check_trash_permission(me: dict[str, Any]) -> bool:
    """Without workspace undo, only a kind-specific policy can allow one's own entries."""
    if roles.can(me, "undo_deletions"):
        return True
    if not any(spec.can_access for spec in registry.edition().trash_kinds.values()):
        raise web.ApiError(403, "not_allowed", "Trash access requires undo permission")
    return False


def _authorized_snapshot(
    row: dict[str, Any], me: dict[str, Any], workspace_undo: bool,
) -> dict[str, Any] | None:
    spec = registry.edition().trash_kinds.get(row["kind"])
    if spec is None or (not workspace_undo and (not spec.can_access or row["deleted_by"] != me["id"])):
        return None
    raw = db.unseal("trash", "payload", row["payload"], row["group_id"], row["id"])
    snapshot = json.loads(raw.decode("utf-8"))
    if spec.can_access and not spec.can_access(me, snapshot):
        return None
    return snapshot


def list_trash(me: dict[str, Any], *, conn: Any = None) -> list[dict[str, Any]]:
    group_id = me["group_id"]
    workspace_undo = _check_trash_permission(me)
    # Authorizing legacy labels requires reading snapshots. Keep the full trash
    # budget out of memory by fetching a few entries at a time.
    with db.connect(group_id, conn=conn) as c, c.cursor(name="list_trash") as rows:
        rows.itersize = 8
        rows.execute(
            """
            SELECT id, group_id, kind, label, payload, deleted_by, deleted_at, purge_after
            FROM trash WHERE group_id = %s AND purge_after > statement_timestamp()
              AND (%s OR deleted_by = %s)
            ORDER BY deleted_at DESC
            """,
            (group_id, workspace_undo, me["id"]),
        )
        return [
            {
                "id": str(r["id"]),
                "kind": r["kind"],
                "label": db.unseal("trash", "label", r["label"], r["group_id"], r["id"]),
                "deleted_at": r["deleted_at"].isoformat(),
                "purge_after": r["purge_after"].isoformat(),
            }
            for r in rows if _authorized_snapshot(r, me, workspace_undo) is not None
        ]


def _live_columns(conn: Any, table_name: str) -> list[str]:
    rows = conn.execute(
        """
        SELECT a.attname
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public' AND c.relname = %s
          AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY a.attnum
        """,
        (table_name,),
    ).fetchall()
    return [r["attname"] for r in rows]


def restore_trash(me: dict[str, Any], trash_id: UUID, *, conn: Any = None) -> dict[str, Any] | None:
    """Consume a trash entry and re-insert its sealed snapshot rows into registered tables."""
    from psycopg import Error as PsycopgError
    from psycopg import sql

    group_id = me["group_id"]
    workspace_undo = _check_trash_permission(me)
    with db.connect(group_id, conn=conn) as c:
        c.execute("SELECT id FROM groups WHERE id = %s FOR UPDATE", (group_id,))
        row = c.execute(
            """
            SELECT id, group_id, kind, label, payload, deleted_by FROM trash
            WHERE id = %s AND group_id = %s AND purge_after > statement_timestamp() FOR UPDATE
            """,
            (trash_id, group_id),
        ).fetchone()
        if not row:
            return None
        snapshot = _authorized_snapshot(row, me, workspace_undo)
        if snapshot is None:
            return None
        spec = registry.edition().trash_kinds[row["kind"]]
        if spec.prepare:
            spec.prepare(c, snapshot)

        c.execute("SAVEPOINT trash_restore")
        try:
            for table_name in spec.tables:
                live_cols = _live_columns(c, table_name)
                live_set = set(live_cols)
                for rec in snapshot.get(table_name, []):
                    present_cols = [col for col in live_cols if col in rec and col in live_set]
                    if not present_cols:
                        continue
                    filtered = {col: rec[col] for col in present_cols}
                    filtered["group_id"] = str(group_id)
                    if "group_id" not in present_cols and "group_id" in live_set:
                        present_cols.append("group_id")
                    cols_sql = sql.SQL(", ").join(sql.Identifier(col) for col in present_cols)
                    c.execute(
                        sql.SQL(
                            "INSERT INTO {} ({}) SELECT {} FROM jsonb_populate_record(NULL::{}, %s::jsonb)"
                        ).format(
                            sql.Identifier(table_name),
                            cols_sql,
                            cols_sql,
                            sql.Identifier(table_name),
                        ),
                        (json.dumps(filtered, default=_trash_json_default),),
                    )
            c.execute("DELETE FROM trash WHERE group_id = %s AND id = %s", (group_id, trash_id))
            c.execute("RELEASE SAVEPOINT trash_restore")
        except PsycopgError:
            c.execute("ROLLBACK TO SAVEPOINT trash_restore")
            raise web.ApiError(
                409,
                "cannot_restore",
                "This deleted item conflicts with current workspace data and can no longer be restored",
            ) from None

        return {
            "id": str(trash_id),
            "kind": row["kind"],
            "label": db.unseal("trash", "label", row["label"], group_id, trash_id),
        }


def purge_expired_trash(group_id: UUID, *, conn: Any = None) -> int:
    """Delete expired 7-day trash rows for one tenant under FORCE RLS."""
    now = datetime.now(UTC)
    with db.connect(group_id, conn=conn) as c:
        cur = c.execute(
            "DELETE FROM trash WHERE group_id = %s AND purge_after <= %s",
            (group_id, now),
        )
        return int(cur.rowcount or 0)

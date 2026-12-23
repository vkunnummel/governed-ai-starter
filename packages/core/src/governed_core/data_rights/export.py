"""Open, human-readable GDPR ZIP export generated straight from the active Catalogue."""

from __future__ import annotations

import io
import json
import threading
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from governed_core import db, regions, registry, roles, web
from governed_core.ai import consents as ai_consents
from governed_core.groups import db as groups_db

MAX_CONCURRENT_EXPORTS = 4
ACTIVITY_PAGE_SIZE = 500

_export_sem = threading.BoundedSemaphore(MAX_CONCURRENT_EXPORTS)
_group_lock = threading.Lock()
_active_groups: set[UUID] = set()


@contextmanager
def _export_slot(group_id: UUID):
    if not _export_sem.acquire(blocking=False):
        raise web.too_many_tries(15, "Export service is busy; please retry shortly")
    try:
        with _group_lock:
            if group_id in _active_groups:
                raise web.ApiError(429, "export_in_progress", "An export is already running for this workspace")
            _active_groups.add(group_id)
        try:
            yield
        finally:
            with _group_lock:
                _active_groups.discard(group_id)
    finally:
        _export_sem.release()


def _activity_pages(conn: Any, me: dict[str, Any]) -> Iterator[list[dict[str, Any]]]:
    """The named cursor keeps one deterministic query open across bounded fetches."""
    owner = roles.is_owner(me)
    with conn.cursor(name="export_activity") as cursor:
        cursor.execute(
            """
            SELECT id, actor_id, event, created_at, request_id, policy_version, scope, enabled,
                   allow_non_regional, backend_id, reason, CASE WHEN %s THEN basis_ids END AS basis_ids
            FROM activity_log
            WHERE group_id = %s AND (%s OR actor_id = %s)
            ORDER BY created_at DESC, id DESC
            """,
            (owner, me["group_id"], owner, me["id"]),
        )
        while rows := cursor.fetchmany(ACTIVITY_PAGE_SIZE):
            for row in rows:
                row["created_at"] = row["created_at"].isoformat()
                row["id"] = str(row["id"])
                if row["actor_id"]:
                    row["actor_id"] = str(row["actor_id"])
            yield rows


def _snapshot(conn: Any, me: dict[str, Any], activity_only: bool) -> dict[str, Any]:
    gid = me["group_id"]
    ed = registry.edition()
    workspace = conn.execute(
        """SELECT g.name, m.role, transaction_timestamp() AS snapshot_at
           FROM groups g JOIN members m ON m.group_id = g.id
           WHERE g.id = %s AND m.id = %s AND m.removed_at IS NULL""", (gid, me["id"]),
    ).fetchone()
    if not workspace or workspace["role"] != me["role"] or not roles.can(me, "export_data"):
        raise web.ApiError(403, "not_allowed", "Export access is unavailable.")
    metadata = {"exported_at": workspace["snapshot_at"].isoformat(), "edition": ed.name}
    if activity_only:
        return metadata
    return {
        **metadata,
        "workspace": {"id": str(gid), "name": db.unseal("groups", "name", workspace["name"], gid, gid),
                      "type": ed.group_type},
        "members": [
            {"id": str(m["id"]), "username": m["username"], "display_name": m["display_name"], "role": m["role"]}
            for m in groups_db.list_members(gid, conn=conn)
        ],
        "switches": groups_db.list_settings(gid, conn=conn),
        "my_ai_consents": ai_consents.list_consents(gid, me["id"], conn=conn),
        "edition_data": {scope: collect(conn, me) for scope, collect in ed.export.scopes.items()},
    }


def _write_data(
    archive: zipfile.ZipFile, data: dict[str, Any], pages: Iterator[list[dict[str, Any]]], *, keep_rows: bool,
) -> dict[str, Any]:
    # Preserve the data.json shape without holding a second copy of the full history.
    count = 0
    newest = oldest = None
    with archive.open("data.json", "w", force_zip64=True) as out:
        out.write(b"{")
        for key, value in data.items():
            out.write(f'{json.dumps(key)}: {json.dumps(value, default=str)},\n'.encode())
        out.write(b'"activity_log": [')
        if keep_rows:
            data["activity_log"] = []  # Custom edition README hooks receive the original complete object.
        for rows in pages:
            if count == 0:
                newest = rows[0]["created_at"]
            else:
                out.write(b",")
            oldest = rows[-1]["created_at"]
            count += len(rows)
            out.write(b",\n".join(json.dumps(row, default=str).encode() for row in rows))
            if keep_rows:
                data["activity_log"].extend(rows)
        out.write(b"]}")
    return {"count": count, "oldest": oldest, "newest": newest, "truncated": False}


def build_export_zip(me: dict[str, Any], *, conn: Any = None, activity_only: bool = False) -> bytes:
    """Export a consistent tenant snapshot. Injected transactions must already pin their snapshot."""
    gid = me["group_id"]
    ed = registry.edition()
    readme = None if activity_only else ed.export.readme
    buf = io.BytesIO()
    with _export_slot(gid), zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        with db.connect(conn=conn) as c:
            if conn is None:
                # SET TRANSACTION must precede even the SELECT that sets the RLS scope.
                c.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            elif c.execute("SHOW transaction_isolation").fetchone()["transaction_isolation"] not in (
                "repeatable read", "serializable",
            ):
                raise ValueError("An export requires a repeatable read or serializable transaction")
            db.scope_to(c, gid)
            data = _snapshot(c, me, activity_only)
            history = _write_data(archive, data, _activity_pages(c, me), keep_rows=readme is not None)

        scope = {"activity_log": "workspace" if roles.is_owner(me) else "requester"}
        counts = {"activity_log": history["count"]}
        description = "data.json contains retained activity and identifiers for review."
        if not activity_only:
            scope.update(members="active", switches="workspace", my_ai_consents="requester",
                         edition_data=sorted(data["edition_data"]))
            counts.update({key: len(data[key]) for key in ("members", "switches", "my_ai_consents")})
            counts["edition_data"] = {key: len(rows) for key, rows in data["edition_data"].items()}
            description += " It also includes active members, switches, your consent settings and authorized records."
        manifest = {
            "workspace_id": str(gid), "edition": ed.name, "snapshot_at": data["exported_at"],
            "scope": scope, "counts": counts,
            "activity_log": {**history, "retention_days": regions.active().activity_log_kept_days},
        }
        archive.writestr("manifest.json", json.dumps(manifest, indent=2))
        archive.writestr("README.txt", readme(data) if readme else (
            f"Workspace data export ({ed.name})\nSnapshot taken at {data['exported_at']}\n\n"
            f"{description} Treat the decrypted archive as private.\n"
            "manifest.json lists the scope, counts and inclusive date range of the activity in this archive.\n"
        ))
    return buf.getvalue()

"""Encrypted CRUD, search, trash cap guard, and GDPR export helpers for starter workspace notes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from governed_core import db, roles, web
from governed_core.data_rights import trash as trash_mod

from starter import rules as starter_rules


def can_see_note(note: dict[str, Any], me: dict[str, Any]) -> bool:
    if note["owner_id"] == me["id"]:
        return True
    if note["visibility"] == "private":
        return False
    return not (roles.is_managed(me) and note["visibility"] == "restricted")


def can_edit_note(note: dict[str, Any], me: dict[str, Any]) -> bool:
    if not roles.can(me, "manage_notes"):
        return False
    if note["owner_id"] == me["id"]:
        return True
    return note["visibility"] in ("shared", "restricted")


def _count_group_notes(conn: Any, group_id: UUID) -> int:
    row = conn.execute("SELECT COUNT(*) AS cnt FROM notes WHERE group_id = %s", (group_id,)).fetchone()
    return int(row["cnt"]) if row else 0


def prepare_restore_note(conn: Any, snapshot: dict[str, Any]) -> None:
    """Enforce MAX_NOTES_PER_GROUP under row lock before restoring a deleted note from trash."""
    restoring = len(snapshot.get("notes") or [])
    row = conn.execute("SELECT COUNT(*) AS cnt FROM notes WHERE group_id = public.app_current_group()").fetchone()
    current = int(row["cnt"]) if row else 0
    if current + restoring > starter_rules.MAX_NOTES_PER_GROUP:
        raise web.ApiError(409, "note_limit_reached", "Workspace note cap reached")


def list_notes(group_id: UUID, me: dict[str, Any], *, conn: Any = None) -> list[dict[str, Any]]:
    with db.connect(group_id, conn=conn) as c:
        rows = c.execute(
            """
            SELECT id, group_id, owner_id, visibility, title, body, tags, created_at, updated_at
            FROM notes WHERE group_id = %s ORDER BY updated_at DESC
            """,
            (group_id,),
        ).fetchall()
    out = [db.unseal_row("notes", r) for r in rows]
    return [n for n in out if can_see_note(n, me)]


def get_note(group_id: UUID, note_id: UUID, *, conn: Any = None) -> dict[str, Any] | None:
    with db.connect(group_id, conn=conn) as c:
        row = c.execute(
            """
            SELECT id, group_id, owner_id, visibility, title, body, tags, created_at, updated_at
            FROM notes WHERE id = %s AND group_id = %s
            """,
            (note_id, group_id),
        ).fetchone()
    return db.unseal_row("notes", row) if row else None


def create_note(
    group_id: UUID,
    owner_id: UUID,
    *,
    title: str,
    body: str,
    tags: list[str],
    visibility: str,
    conn: Any = None,
) -> dict[str, Any]:
    nid = uuid.uuid4()
    now = datetime.now(UTC)
    sealed_title = db.seal("notes", "title", title, group_id, nid)
    sealed_body = db.seal("notes", "body", body, group_id, nid)
    sealed_tags = db.seal("notes", "tags", tags, group_id, nid)

    with db.connect(group_id, conn=conn) as c:
        c.execute("SELECT id FROM groups WHERE id = %s FOR UPDATE", (group_id,))
        if _count_group_notes(c, group_id) >= starter_rules.MAX_NOTES_PER_GROUP:
            raise ValueError("note_limit_reached")
        c.execute(
            """
            INSERT INTO notes (id, group_id, owner_id, visibility, title, body, tags, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (nid, group_id, owner_id, visibility, sealed_title, sealed_body, sealed_tags, now, now),
        )
        return get_note(group_id, nid, conn=c) or {}


def update_note(
    group_id: UUID,
    note_id: UUID,
    *,
    title: str | None = None,
    body: str | None = None,
    tags: list[str] | None = None,
    visibility: str | None = None,
    conn: Any = None,
) -> dict[str, Any] | None:
    now = datetime.now(UTC)
    with db.connect(group_id, conn=conn) as c:
        existing = get_note(group_id, note_id, conn=c)
        if not existing:
            return None
        next_title = existing["title"] if title is None else title
        next_body = existing["body"] if body is None else body
        next_tags = existing["tags"] if tags is None else tags
        next_vis = existing["visibility"] if visibility is None else visibility
        c.execute(
            """
            UPDATE notes
            SET title = %s, body = %s, tags = %s, visibility = %s, updated_at = %s
            WHERE id = %s AND group_id = %s
            """,
            (
                db.seal("notes", "title", next_title, group_id, note_id),
                db.seal("notes", "body", next_body, group_id, note_id),
                db.seal("notes", "tags", next_tags, group_id, note_id),
                next_vis,
                now,
                note_id,
                group_id,
            ),
        )
        return get_note(group_id, note_id, conn=c)


def delete_note_to_trash(group_id: UUID, note_id: UUID, actor_id: UUID, *, conn: Any = None) -> bool:
    with db.connect(group_id, conn=conn) as c:
        row = c.execute(
            "SELECT to_jsonb(n) AS snap, title FROM notes n WHERE id = %s AND group_id = %s FOR UPDATE",
            (note_id, group_id),
        ).fetchone()
        if not row:
            return False
        label = db.unseal("notes", "title", row["title"], group_id, note_id) or "Untitled note"
        trash_mod.put_in_trash(
            group_id,
            kind="note",
            label=label,
            deleted_by=actor_id,
            rows_by_table={"notes": [row["snap"]]},
            conn=c,
        )
        c.execute("DELETE FROM notes WHERE id = %s AND group_id = %s", (note_id, group_id))
        return True


def search_notes(conn: Any, me: dict[str, Any], query: str) -> list[dict[str, Any]]:
    needle = query.lower()
    matches: list[dict[str, Any]] = []
    for note in list_notes(me["group_id"], me, conn=conn):
        haystack = f"{note['title']} {note['body']} {' '.join(note.get('tags') or [])}".lower()
        if needle in haystack:
            matches.append({"id": str(note["id"]), "title": note["title"], "visibility": note["visibility"]})
    return matches


def export_notes(conn: Any, me: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "id": str(n["id"]),
            "owner_id": str(n["owner_id"]),
            "visibility": n["visibility"],
            "title": n["title"],
            "body": n["body"],
            "tags": n.get("tags") or [],
            "created_at": n["created_at"].isoformat(),
            "updated_at": n["updated_at"].isoformat(),
        }
        for n in list_notes(me["group_id"], me, conn=conn)
    ]

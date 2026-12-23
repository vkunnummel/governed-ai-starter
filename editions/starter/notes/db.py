"""Encrypted CRUD, search, trash cap guard, and GDPR export helpers for starter workspace notes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from governed_core import db, roles, web
from governed_core.data_rights import trash as trash_mod

from starter import rules as starter_rules
from starter.assistant import audit
from starter.notes import consent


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


def can_access_trash(me: dict[str, Any], snapshot: dict[str, Any]) -> bool:
    """Apply the original visibility even to legacy entries with a title as their label."""
    rows = snapshot.get("notes") or []
    if len(rows) != 1 or str(rows[0].get("group_id")) != str(me["group_id"]):
        return False
    note = rows[0]
    if note.get("visibility") == "private":
        return str(note.get("owner_id")) == str(me["id"]) and roles.can(me, "manage_notes")
    return note.get("visibility") in ("shared", "restricted") and roles.can(me, "undo_deletions")


def prepare_restore_note(conn: Any, snapshot: dict[str, Any]) -> None:
    """Enforce MAX_NOTES_PER_GROUP under row lock before restoring a deleted note from trash."""
    restoring = len(snapshot.get("notes") or [])
    row = conn.execute("SELECT COUNT(*) AS cnt FROM notes WHERE group_id = public.app_current_group()").fetchone()
    current = int(row["cnt"]) if row else 0
    if current + restoring > starter_rules.MAX_NOTES_PER_GROUP:
        raise web.ApiError(409, "note_limit_reached", "Workspace note cap reached")
    # Invalidate tabs opened before deletion. Legacy snapshots predate revisions.
    for note in snapshot.get("notes") or []:
        note["revision"] = note.get("revision", 0) + 1


def list_notes(group_id: UUID, me: dict[str, Any], *, conn: Any = None) -> list[dict[str, Any]]:
    with db.connect(group_id, conn=conn) as c:
        rows = c.execute(
            """
            SELECT id, group_id, owner_id, visibility, revision,
                   title, body, tags, created_at, updated_at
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
            SELECT id, group_id, owner_id, visibility, revision,
                   title, body, tags, consent_history, created_at, updated_at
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
        active = c.execute(
            "SELECT id FROM members WHERE group_id = %s AND id = %s AND removed_at IS NULL FOR SHARE",
            (group_id, owner_id),
        ).fetchone()
        if not active:
            raise web.not_found("Member")
        if _count_group_notes(c, group_id) >= starter_rules.MAX_NOTES_PER_GROUP:
            raise ValueError("note_limit_reached")
        history = consent.record_revision(c, group_id, nid, owner_id, visibility)
        c.execute(
            """
            INSERT INTO notes (id, group_id, owner_id, visibility, title, body, tags, consent_history, created_at, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (nid, group_id, owner_id, visibility, sealed_title, sealed_body, sealed_tags, history, now, now),
        )
        return get_note(group_id, nid, conn=c) or {}


def update_note(
    group_id: UUID,
    note_id: UUID,
    *,
    actor_id: UUID,
    revision: int,
    draft_request_id: str | None = None,
    title: str | None = None,
    body: str | None = None,
    tags: list[str] | None = None,
    visibility: str | None = None,
    conn: Any = None,
) -> dict[str, Any]:
    with db.connect(group_id, conn=conn) as c:
        # Hold membership and visibility stable until commit. Check access before
        # reporting a conflict so an invisible note never reveals its existence.
        current = c.execute(
            """
            SELECT n.owner_id, n.visibility, n.consent_history, m.role
            FROM notes n JOIN members m ON m.group_id = n.group_id
            WHERE n.group_id = %s AND n.id = %s AND m.id = %s AND m.removed_at IS NULL
            FOR SHARE OF m FOR UPDATE OF n
            """,
            (group_id, note_id, actor_id),
        ).fetchone()
        if not current:
            raise web.not_found("Note")
        actor = {"id": actor_id, "role": current["role"]}
        if not can_see_note(current, actor):
            raise web.not_found("Note")
        if not can_edit_note(current, actor):
            raise web.ApiError(403, "not_allowed", "You cannot edit this note")
        if visibility is not None and visibility != current["visibility"] and current["owner_id"] != actor_id:
            raise web.ApiError(403, "not_allowed", "Only the note owner can change visibility")

        history = consent.record_revision(
            c, group_id, note_id, current["owner_id"], visibility or current["visibility"], previous=current,
        )
        updated = c.execute(
            """
            UPDATE notes
            SET title = COALESCE(%s, title), body = COALESCE(%s, body),
                tags = COALESCE(%s, tags), visibility = COALESCE(%s, visibility),
                consent_history = %s, updated_at = clock_timestamp(), revision = revision + 1
            WHERE id = %s AND group_id = %s AND revision = %s
            RETURNING id, group_id, owner_id, visibility, revision,
                      title, body, tags, created_at, updated_at
            """,
            (
                db.seal("notes", "title", title, group_id, note_id),
                db.seal("notes", "body", body, group_id, note_id),
                db.seal("notes", "tags", tags, group_id, note_id),
                visibility,
                history,
                note_id,
                group_id,
                revision,
            ),
        ).fetchone()
        if not updated:
            raise web.ApiError(409, "note_conflict", "This note changed. Review the latest version before saving.")
        if draft_request_id is not None:
            if body is None:
                raise web.ApiError(422, "missing_body", "A draft save must include the proposed note body.")
            audit.record_save(c, group_id, actor_id, note_id, draft_request_id)
        return db.unseal_row("notes", updated)


def delete_note_to_trash(
    group_id: UUID, note_id: UUID, actor_id: UUID, *, revision: int, conn: Any = None,
) -> bool:
    with db.connect(group_id, conn=conn) as c:
        c.execute("SELECT id FROM groups WHERE id = %s FOR UPDATE", (group_id,))
        row = c.execute(
            """SELECT to_jsonb(n) AS snap, n.title, n.visibility, n.revision FROM notes n
               JOIN members m ON m.group_id = n.group_id AND m.id = n.owner_id
               WHERE n.id = %s AND n.group_id = %s AND n.owner_id = %s AND m.removed_at IS NULL
               FOR SHARE OF m FOR UPDATE OF n""",
            (note_id, group_id, actor_id),
        ).fetchone()
        if not row:
            return False
        if row["revision"] != revision:
            raise web.ApiError(409, "note_conflict", "This note changed. Review the latest version before deleting.")
        label = "Private note"
        if row["visibility"] != "private":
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
            "revision": n["revision"],
            "title": n["title"],
            "body": n["body"],
            "tags": n.get("tags") or [],
            "created_at": n["created_at"].isoformat(),
            "updated_at": n["updated_at"].isoformat(),
        }
        for n in list_notes(me["group_id"], me, conn=conn)
    ]

"""Workspace Notes policy for departing members. No note contents enter this workflow."""

from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends
from governed_core import db, deps, roles, schemas, web
from governed_core.groups import db as groups_db

from starter.notes import consent

router = APIRouter()


def prepare_member_purge(group_id: UUID, due: list[UUID], conn: Any) -> set[UUID]:
    """Expire private notes, retaining removed owners while team work needs a recipient."""
    expired = conn.execute(
        """DELETE FROM notes
           WHERE group_id = %s AND owner_id = ANY(%s) AND visibility = 'private'""",
        (group_id, due),
    )
    if expired.rowcount:
        groups_db.log_event(group_id, None, "private_notes_expired", conn=conn)
    remaining = conn.execute(
        "SELECT DISTINCT owner_id FROM notes WHERE group_id = %s AND owner_id = ANY(%s)",
        (group_id, due),
    ).fetchall()
    return {r["owner_id"] for r in remaining}


@router.get("/members/removed")
def removed_members(me: dict = Depends(deps.require("remove_members"))) -> dict:
    """Report the recovery deadline and pending team work without listing private data."""
    interval = groups_db.member_recovery_interval()
    with db.connect(me["group_id"]) as c:
        rows = c.execute(
            """
            SELECT m.id, m.username, m.removed_at + %s::interval AS recover_until,
                   m.removed_at + %s::interval > statement_timestamp() AS recoverable,
                   count(n.id) AS team_notes
            FROM members m LEFT JOIN notes n
              ON n.group_id = m.group_id AND n.owner_id = m.id AND n.visibility IN ('shared', 'restricted')
            WHERE m.group_id = %s AND m.removed_at IS NOT NULL
            GROUP BY m.id ORDER BY m.removed_at DESC, m.id
            """,
            (interval, interval, me["group_id"]),
        ).fetchall()
    return {"members": [{**r, "needs_reassignment": r["team_notes"] > 0} for r in rows]}


class ReassignNotes(schemas.Strict):
    recipient_id: UUID


@router.post("/members/{member_id}/reassign-notes")
def reassign_notes(
    member_id: UUID, body: ReassignNotes, me: dict = Depends(deps.require("remove_members")),
) -> dict:
    """Transfer team notes explicitly without changing visibility or granting AI consent."""
    gid = me["group_id"]
    with db.connect(gid) as c:
        c.execute("SELECT id FROM groups WHERE id = %s FOR UPDATE", (gid,))
        source = c.execute(
            "SELECT id FROM members WHERE group_id = %s AND id = %s AND removed_at IS NOT NULL FOR UPDATE",
            (gid, member_id),
        ).fetchone()
        if not source:
            raise web.not_found("Removed member")
        recipient = c.execute(
            "SELECT id, role FROM members WHERE group_id = %s AND id = %s AND removed_at IS NULL FOR SHARE",
            (gid, body.recipient_id),
        ).fetchone()
        if not recipient or roles.is_managed(recipient) or not roles.can(recipient, "manage_notes"):
            raise web.ApiError(422, "invalid_recipient", "Choose an active workspace owner or editor.")
        notes = c.execute(
            """SELECT id, owner_id, consent_history FROM notes
               WHERE group_id = %s AND owner_id = %s AND visibility IN ('shared', 'restricted')
               ORDER BY id FOR UPDATE""",
            (gid, member_id),
        ).fetchall()
        if notes:
            with c.cursor() as cur:
                cur.executemany(
                    """UPDATE notes SET owner_id = %s, revision = revision + 1,
                              updated_at = clock_timestamp(), consent_history = %s
                       WHERE group_id = %s AND id = %s""",
                    (
                        (body.recipient_id, consent.record_transfer(gid, row, body.recipient_id), gid, row["id"])
                        for row in notes
                    ),
                )
            groups_db.log_event(gid, me["id"], "team_notes_reassigned", conn=c)
    return {"reassigned": len(notes)}

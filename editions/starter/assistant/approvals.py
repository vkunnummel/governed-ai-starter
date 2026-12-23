"""One-time approval of a particular note revision, prompt, destination and policy state."""

import json
from typing import Any
from uuid import UUID, uuid4

from governed_core import crypto, roles, web
from governed_core.ai import consents
from governed_core.groups import db as groups_db

from starter.assistant.pipelines import SUGGEST_ACTIONS_CAPABILITY
from starter.notes import consent
from starter.notes import db as notes_db

PREVIEW_TTL_SECONDS = 300


def purge_expired(group_id: UUID, conn: Any) -> None:
    conn.execute(
        "DELETE FROM ai_previews WHERE group_id = %s AND expires_at <= statement_timestamp()", (group_id,),
    )


def locked_state(conn: Any, me: dict, note_id: UUID, basis_ids: list[UUID]) -> tuple[dict, dict]:
    """Keep the authorization inputs stable through issue or consumption of a reference."""
    gid = me["group_id"]
    # Membership additions and restorations take the workspace lock exclusively.
    conn.execute("SELECT id FROM groups WHERE id = %s FOR SHARE", (gid,))
    members = conn.execute(
        "SELECT id, role, removed_at FROM members WHERE group_id = %s ORDER BY id FOR SHARE", (gid,),
    ).fetchall()
    actor = next((r for r in members if r["id"] == me["id"] and r["removed_at"] is None), None)
    if not actor or actor["role"] != me["role"] or not roles.can(actor, "use_assistant"):
        raise web.ApiError(403, "not_allowed", "AI access is unavailable.")
    switch = conn.execute(
        """SELECT value, updated_at, audit_id FROM group_settings
           WHERE group_id = %s AND key = 'assistant_enabled' FOR SHARE""", (gid,),
    ).fetchone()
    if switch and switch["audit_id"]:
        basis_ids.append(switch["audit_id"])
    if not switch or not switch["value"]:
        raise web.ApiError(403, "assistant_off", "AI assistant is switched off for this workspace")
    conn.execute("SELECT id FROM notes WHERE group_id = %s AND id = %s FOR SHARE", (gid, note_id))
    note = notes_db.get_note(gid, note_id, conn=conn)
    if not note or not notes_db.can_see_note(note, me):
        raise web.not_found("Note")
    if not notes_db.can_edit_note(note, me):
        raise web.ApiError(403, "not_allowed", "Only editors of this note can request AI drafts")

    subjects = consent.resolve(note, conn).subject_ids | {str(me["id"])}
    grants = conn.execute(
        """SELECT member_id, granted, allow_non_regional, policy_version, updated_at, server_issued, audit_id
           FROM ai_consents WHERE group_id = %s AND scope = %s AND member_id = ANY(%s)
           ORDER BY member_id FOR SHARE""",
        (gid, SUGGEST_ACTIONS_CAPABILITY.required_consent_scope, [UUID(mid) for mid in subjects]),
    ).fetchall()
    basis_ids.extend(row["audit_id"] for row in grants if row["audit_id"])
    names = tuple(
        part for m in groups_db.list_members(gid, include_removed=True, conn=conn)
        for part in (m.get("display_name"), m["username"]) if part
    )
    state = {
        "title": note["title"], "body": note["body"], "member_names": names, "group_name": me["group_name"],
    }
    # Keep participant IDs and grant data out of both the pipeline and API response.
    binding = {
        "group": gid, "actor": me["id"], "role": actor["role"], "note": note_id, "revision": note["revision"],
        "subjects": sorted(subjects), "grants": grants, "policy": consents.POLICY_VERSION,
        "switch_updated": switch["updated_at"], "capability": SUGGEST_ACTIONS_CAPABILITY.id,
    }
    return state, binding


def digest(ref: UUID, binding: dict, payload: dict, sensitivity: str, backend: Any) -> str:
    fields = [ref, binding, payload, sensitivity, backend.id, backend.destination_id]
    canonical = json.dumps(fields, sort_keys=True, default=str, separators=(",", ":"), ensure_ascii=False)
    return crypto.lookup_hash("starter-preview-v1:" + canonical)


def issue(conn: Any, binding: dict, payload: dict, sensitivity: str, backend: Any) -> dict:
    ref = uuid4()
    key = digest(ref, binding, payload, sensitivity, backend)
    row = conn.execute(
        """INSERT INTO ai_previews (group_id, binding_hash, expires_at)
           VALUES (%s, %s, clock_timestamp() + make_interval(secs => %s)) RETURNING expires_at""",
        (binding["group"], key, PREVIEW_TTL_SECONDS),
    ).fetchone()
    return {"preview_ref": ref, "expires_at": row["expires_at"]}


def consume(conn: Any, gid: UUID, key: str) -> None:
    deleted = conn.execute(
        """DELETE FROM ai_previews
           WHERE group_id = %s AND binding_hash = %s AND expires_at > clock_timestamp()""", (gid, key),
    )
    if deleted.rowcount != 1:
        raise web.ApiError(409, "preview_required", "This preview is no longer valid. Review a new preview.")

"""HTTP routes for the starter Style B AI Assistant (two-step preview -> execute, zero DB writes)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends
from governed_core import ai as core_ai
from governed_core import db, deps, schemas, web
from governed_core.groups import db as groups_db
from pydantic import Field

from starter.assistant.pipelines import SUGGEST_ACTIONS_PIPELINE
from starter.notes import db as notes_db

router = APIRouter()


class ExecuteActionsIn(schemas.Strict):
    prompt_text: str | None = Field(default=None, min_length=1, max_length=6000)
    preferred_backend_id: str | None = Field(default=None, min_length=1, max_length=64)


def _load_note_state(note_id: UUID, me: dict, conn) -> dict:
    if not groups_db.get_setting(me["group_id"], "assistant_enabled", False, conn=conn):
        raise web.ApiError(403, "assistant_off", "AI assistant is switched off for this workspace")
    note = notes_db.get_note(me["group_id"], note_id, conn=conn)
    if not note or not notes_db.can_see_note(note, me):
        raise web.not_found("Note")
    if not notes_db.can_edit_note(note, me):
        raise web.ApiError(403, "not_allowed", "Only editors of this note can request AI drafts")
    members = groups_db.list_members(me["group_id"], include_removed=True, conn=conn)
    names = tuple(
        part
        for m in members
        for part in (m.get("display_name", ""), m.get("username", ""))
        if part
    )
    return {
        "title": note["title"],
        "body": note["body"],
        "member_names": names,
        "group_name": me.get("group_name", ""),
    }


@router.post("/notes/{note_id}/assistant/actions/preview")
def preview_actions(note_id: UUID, me: dict = Depends(deps.require("use_assistant"))) -> dict:
    with db.connect(me["group_id"]) as c:
        initial_state = _load_note_state(note_id, me, c)
        outcome = core_ai.run_preview(
            SUGGEST_ACTIONS_PIPELINE,
            initial_state,
            me,
            entities=(core_ai.EntityRef("notes", note_id),),
            conn=c,
        )
    return {
        "preview_text": outcome.preview_text,
        "allowed_backends": list(outcome.allowed_backends),
        "effective_sensitivity": outcome.effective_sensitivity,
        "configured": outcome.configured,
    }


@router.post("/notes/{note_id}/assistant/actions/execute")
def execute_actions(
    note_id: UUID,
    body: ExecuteActionsIn,
    me: dict = Depends(deps.require("use_assistant")),
) -> dict:
    with db.connect(me["group_id"]) as c:
        initial_state = _load_note_state(note_id, me, c)
    outcome = core_ai.run_execute(
        SUGGEST_ACTIONS_PIPELINE,
        initial_state,
        me,
        entities=(core_ai.EntityRef("notes", note_id),),
        prompt_override=body.prompt_text,
        preferred_backend_id=body.preferred_backend_id,
    )
    return {
        "backend_id": outcome.backend_id,
        "effective_sensitivity": outcome.effective_sensitivity,
        "draft": outcome.draft.model_dump() if outcome.draft else {},
    }

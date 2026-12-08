"""HTTP CRUD routes for starter workspace notes."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, Response
from governed_core import deps, limits, schemas, web
from pydantic import Field

from starter.notes import db as notes_db

router = APIRouter()


class NoteCreateIn(schemas.Strict):
    title: str = Field(min_length=1, max_length=160)
    body: str = Field(default="", max_length=6000)
    tags: list[str] = Field(default_factory=list, max_length=10)
    visibility: str = Field(default="private", pattern=r"^(private|shared|restricted)$")


class NoteUpdateIn(schemas.Strict):
    title: str | None = Field(default=None, min_length=1, max_length=160)
    body: str | None = Field(default=None, max_length=6000)
    tags: list[str] | None = Field(default=None, max_length=10)
    visibility: str | None = Field(default=None, pattern=r"^(private|shared|restricted)$")


def _present(note: dict, me: dict) -> dict:
    return {
        "id": str(note["id"]),
        "owner_id": str(note["owner_id"]),
        "visibility": note["visibility"],
        "title": note["title"],
        "body": note["body"],
        "tags": note.get("tags") or [],
        "can_edit": notes_db.can_edit_note(note, me),
        "created_at": note["created_at"].isoformat(),
        "updated_at": note["updated_at"].isoformat(),
    }


@router.get("/notes")
def list_notes(me: deps.Me) -> dict:
    return {"notes": [_present(n, me) for n in notes_db.list_notes(me["group_id"], me)]}


@router.post("/notes", status_code=201)
def create_note(body: NoteCreateIn, me: dict = Depends(deps.require("manage_notes"))) -> dict:
    if wait := limits.hit_rate("notes_write", str(me["id"]), limit=30, window_seconds=60):
        raise web.too_many_tries(wait)
    clean_tags = [t.strip()[:30] for t in body.tags if t.strip()]
    try:
        created = notes_db.create_note(
            me["group_id"],
            me["id"],
            title=body.title,
            body=body.body,
            tags=clean_tags,
            visibility=body.visibility,
        )
    except ValueError as exc:
        if str(exc) == "note_limit_reached":
            raise web.ApiError(409, "note_limit_reached", "Workspace note cap reached") from None
        raise
    return _present(created, me)


@router.get("/notes/{note_id}")
def get_note(note_id: UUID, me: deps.Me) -> dict:
    note = notes_db.get_note(me["group_id"], note_id)
    if not note or not notes_db.can_see_note(note, me):
        raise web.not_found("Note")
    return _present(note, me)


@router.patch("/notes/{note_id}")
def update_note(note_id: UUID, body: NoteUpdateIn, me: dict = Depends(deps.require("manage_notes"))) -> dict:
    if wait := limits.hit_rate("notes_write", str(me["id"]), limit=30, window_seconds=60):
        raise web.too_many_tries(wait)
    note = notes_db.get_note(me["group_id"], note_id)
    if not note or not notes_db.can_see_note(note, me):
        raise web.not_found("Note")
    if not notes_db.can_edit_note(note, me):
        raise web.ApiError(403, "not_allowed", "You cannot edit this note")
    clean_tags = [t.strip()[:30] for t in body.tags if t.strip()] if body.tags is not None else None
    updated = notes_db.update_note(
        me["group_id"],
        note_id,
        title=body.title,
        body=body.body,
        tags=clean_tags,
        visibility=body.visibility,
    )
    if not updated:
        raise web.not_found("Note")
    return _present(updated, me)


@router.delete("/notes/{note_id}", status_code=204)
def delete_note(note_id: UUID, me: dict = Depends(deps.require("manage_notes"))) -> Response:
    if wait := limits.hit_rate("notes_write", str(me["id"]), limit=30, window_seconds=60):
        raise web.too_many_tries(wait)
    note = notes_db.get_note(me["group_id"], note_id)
    if not note or not notes_db.can_see_note(note, me):
        raise web.not_found("Note")
    if note["owner_id"] != me["id"]:
        raise web.ApiError(403, "not_allowed", "Only the note owner can delete a note")
    notes_db.delete_note_to_trash(me["group_id"], note_id, me["id"])
    return Response(status_code=204)

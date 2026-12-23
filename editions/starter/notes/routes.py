"""HTTP CRUD routes for starter workspace notes."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from governed_core import deps, limits, schemas, web
from pydantic import Field, StringConstraints

from starter.notes import db as notes_db
from starter.rules import MAX_NOTE_CHARS

router = APIRouter()

# Preserve indentation and line breaks in the exact text the editor approved.
NoteBody = Annotated[str, StringConstraints(strip_whitespace=False, max_length=MAX_NOTE_CHARS)]


class NoteCreateIn(schemas.Strict):
    title: str = Field(min_length=1, max_length=160)
    body: NoteBody = ""
    tags: list[str] = Field(default_factory=list, max_length=10)
    visibility: str = Field(default="private", pattern=r"^(private|shared|restricted)$")


class NoteUpdateIn(schemas.Strict):
    revision: int = Field(strict=True, ge=1, le=2**63 - 1)
    draft_request_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    title: str | None = Field(default=None, min_length=1, max_length=160)
    body: NoteBody | None = None
    tags: list[str] | None = Field(default=None, max_length=10)
    visibility: str | None = Field(default=None, pattern=r"^(private|shared|restricted)$")


def _present(note: dict, me: dict) -> dict:
    return {
        "id": str(note["id"]),
        "owner_id": str(note["owner_id"]),
        "visibility": note["visibility"],
        "revision": note["revision"],
        "title": note["title"],
        "body": note["body"],
        "tags": note.get("tags") or [],
        "can_edit": notes_db.can_edit_note(note, me),
        "created_at": note["created_at"].isoformat(),
        "updated_at": note["updated_at"].isoformat(),
    }


@router.get("/notes")
def list_notes(me: deps.Me) -> dict:
    return {
        "notes": [_present(n, me) for n in notes_db.list_notes(me["group_id"], me)],
        "max_note_chars": MAX_NOTE_CHARS,
    }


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
    clean_tags = [t.strip()[:30] for t in body.tags if t.strip()] if body.tags is not None else None
    updated = notes_db.update_note(
        me["group_id"],
        note_id,
        actor_id=me["id"],
        revision=body.revision,
        draft_request_id=body.draft_request_id,
        title=body.title,
        body=body.body,
        tags=clean_tags,
        visibility=body.visibility,
    )
    return _present(updated, me)


@router.delete("/notes/{note_id}", status_code=204)
def delete_note(
    note_id: UUID, revision: Annotated[int, Query(ge=1, le=2**63 - 1)],
    me: dict = Depends(deps.require("manage_notes")),
) -> Response:
    if wait := limits.hit_rate("notes_write", str(me["id"]), limit=30, window_seconds=60):
        raise web.too_many_tries(wait)
    note = notes_db.get_note(me["group_id"], note_id)
    if not note or not notes_db.can_see_note(note, me):
        raise web.not_found("Note")
    if note["owner_id"] != me["id"]:
        raise web.ApiError(403, "not_allowed", "Only the note owner can delete a note")
    if not notes_db.delete_note_to_trash(me["group_id"], note_id, me["id"], revision=revision):
        raise web.not_found("Note")
    return Response(status_code=204)

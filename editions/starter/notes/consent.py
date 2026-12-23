"""Record who a note may concern. Actual grants are always checked live by core."""

from typing import Any
from uuid import UUID

from governed_core import db, roles, web
from governed_core.registry import ResolvedEntity
from governed_metamodel.lattice import PERSONAL, RESTRICTED, SHARED

_LEVEL = {"private": PERSONAL, "shared": SHARED, "restricted": RESTRICTED}


def _active(conn: Any, gid: UUID) -> dict[str, bool]:
    """Only membership IDs and managed status are needed for policy."""
    rows = conn.execute(
        "SELECT id, role FROM members WHERE group_id = %s AND removed_at IS NULL", (gid,),
    ).fetchall()
    return {str(row["id"]): roles.is_managed(row["role"]) for row in rows}


def record_revision(
    conn: Any, gid: UUID, nid: UUID, owner: UUID, visibility: str, *, previous: dict | None = None,
) -> bytes | None:
    """Accumulate subjects and sensitivity without retaining text or a grant snapshot."""
    subjects = {str(owner)}
    levels = {_LEVEL[visibility]}
    if previous is not None:
        history = db.unseal("notes", "consent_history", previous["consent_history"], gid, nid)
        if not history:
            return None  # Editing a legacy note cannot establish its past.
        subjects.update(history["subjects"])
        levels.update(history["levels"])

    if visibility != "private":
        for mid, managed in _active(conn, gid).items():
            if visibility == "shared" or not managed:
                subjects.add(mid)
                if managed:
                    levels.add(RESTRICTED)

    history = {"subjects": sorted(subjects), "levels": sorted(levels)}
    return db.seal("notes", "consent_history", history, gid, nid)


def record_transfer(gid: UUID, row: dict, recipient: UUID) -> bytes | None:
    """Keep both owners in the history even across repeated transfers."""
    history = db.unseal("notes", "consent_history", row["consent_history"], gid, row["id"])
    if not history:
        return None
    history["subjects"] = sorted(set(history["subjects"]) | {str(row["owner_id"]), str(recipient)})
    return db.seal("notes", "consent_history", history, gid, row["id"])


def resolve(note: dict, conn: Any) -> ResolvedEntity:
    """Check history only after verifying that the caller can see the note."""
    history = note["consent_history"]
    if not history or not history.get("subjects") or not history.get("levels"):
        raise web.ApiError(
            403, "consent_review_required", "AI is unavailable because this note has incomplete consent history.",
        )
    active = _active(conn, note["group_id"])
    subjects = set(history["subjects"]) | {str(note["owner_id"])}
    if not subjects.issubset(active):
        # A purged UUID is unknown to core, which otherwise treats it as a
        # non-consentable subject. A higher sensitivity alone is insufficient.
        raise web.ApiError(
            403, "consent_review_required", "AI is unavailable because prior participation cannot be verified.",
        )
    if note["visibility"] == "shared":
        # A managed reader joining since the last save still imposes the floor.
        subjects.update(mid for mid, managed in active.items() if managed)
    return ResolvedEntity(
        visible=True,
        subject_ids=frozenset(subjects),
        sensitivity_levels=frozenset(history["levels"]) | {_LEVEL[note["visibility"]]},
    )

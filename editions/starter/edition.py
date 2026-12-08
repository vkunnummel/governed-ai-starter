"""Starter Edition registration wired into governed_core."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from governed_core import ai as core_ai
from governed_core import roles
from governed_core.groups import db as groups_db
from governed_core.registry import Edition, Export, ResolvedEntity, SearchProvider, Switch, TrashKind
from governed_metamodel.lattice import PERSONAL, RESTRICTED, SHARED

from starter import catalogue as starter_catalogue
from starter import rules as starter_rules
from starter.assistant import routes as assistant_routes
from starter.assistant.pipelines import SUGGEST_ACTIONS_CAPABILITY, SUGGEST_ACTIONS_PIPELINE
from starter.notes import db as notes_db
from starter.notes import routes as notes_routes


def _me_fields(me: dict[str, Any], switches: dict[str, bool], _conn: Any) -> dict[str, Any]:
    assistant_on = bool(switches.get("assistant_enabled", False))
    return {
        "can_use_assistant": core_ai.configured() and assistant_on and roles.can(me, "use_assistant"),
    }


def _resolve_entity(table: str, row_id: UUID, me: dict[str, Any], conn: Any) -> ResolvedEntity | None:
    """Seam B example: map note visibility to sensitivity & co-subjects under RLS.

    - ``private`` -> ``personal`` sensitivity, subject = ``{owner}``.
    - ``shared`` -> ``shared`` sensitivity, subjects = ALL workspace members (including
      any ``MANAGED`` members, which causes ``governed_core.ai.resolver`` to escalate
      effective sensitivity to floor-locked ``restricted`` automatically!).
    - ``restricted`` -> ``restricted`` (floor-locked) sensitivity, subjects = all
      non-managed editors + owner who share access to restricted workspace notes.
    """
    if table != "notes":
        return None
    note = notes_db.get_note(me["group_id"], row_id, conn=conn)
    if note is None or not notes_db.can_see_note(note, me):
        return ResolvedEntity(visible=False, subject_ids=frozenset())

    vis = note["visibility"]
    owner = str(note["owner_id"])
    if vis == "restricted":
        members = groups_db.list_members(me["group_id"], include_removed=True, conn=conn)
        editor_ids = frozenset(str(m["id"]) for m in members if not roles.is_managed(m))
        return ResolvedEntity(
            visible=True,
            subject_ids=editor_ids | {owner},
            sensitivity_levels=frozenset({RESTRICTED}),
        )
    if vis == "shared":
        members = groups_db.list_members(me["group_id"], include_removed=True, conn=conn)
        all_member_ids = frozenset(str(m["id"]) for m in members)
        return ResolvedEntity(
            visible=True,
            subject_ids=all_member_ids | {owner},
            sensitivity_levels=frozenset({SHARED}),
        )
    return ResolvedEntity(
        visible=True,
        subject_ids=frozenset({owner}),
        sensitivity_levels=frozenset({PERSONAL}),
    )


EDITION = Edition(
    name="starter",
    group_type="workspace",
    roles=starter_rules.ROLES,
    permissions=starter_rules.EDITION_PERMISSIONS,
    limits=starter_rules.LIMITS,
    tables=starter_catalogue.TABLES,
    routers=(notes_routes.router, assistant_routes.router),
    switches=(Switch("assistant_enabled"),),
    trash_kinds={"note": TrashKind(tables=("notes",), prepare=notes_db.prepare_restore_note)},
    export=Export(scopes={"notes": notes_db.export_notes}),
    search=(SearchProvider(type="notes", search=notes_db.search_notes),),
    me_fields=_me_fields,
    resolve_entity=_resolve_entity,
    ai_capabilities=(SUGGEST_ACTIONS_CAPABILITY,),
    ai_pipelines=(SUGGEST_ACTIONS_PIPELINE,),
)

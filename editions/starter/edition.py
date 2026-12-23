"""Starter Edition registration wired into governed_core."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from governed_core import ai as core_ai
from governed_core import roles
from governed_core.ai import readiness
from governed_core.registry import Edition, Export, ResolvedEntity, SearchProvider, Switch, TrashKind

from starter import catalogue as starter_catalogue
from starter import rules as starter_rules
from starter.assistant import approvals
from starter.assistant import routes as assistant_routes
from starter.assistant.pipelines import SUGGEST_ACTIONS_CAPABILITY, SUGGEST_ACTIONS_PIPELINE
from starter.notes import consent, offboarding
from starter.notes import db as notes_db
from starter.notes import routes as notes_routes


def _me_fields(me: dict[str, Any], switches: dict[str, bool], _conn: Any) -> dict[str, Any]:
    assistant_on = bool(switches.get("assistant_enabled", False))
    available = core_ai.configured() and readiness.available(
        core_ai.default_backends(ed=EDITION), SUGGEST_ACTIONS_CAPABILITY.required_quality,
    )
    return {
        "assistant_available": available,
        "can_use_assistant": available and assistant_on and roles.can(me, "use_assistant"),
    }


def _resolve_entity(table: str, row_id: UUID, me: dict[str, Any], conn: Any) -> ResolvedEntity | None:
    if table != "notes":
        return None
    note = notes_db.get_note(me["group_id"], row_id, conn=conn)
    if note is None or not notes_db.can_see_note(note, me):
        return ResolvedEntity(visible=False, subject_ids=frozenset())
    return consent.resolve(note, conn)


EDITION = Edition(
    name="starter",
    group_type="workspace",
    roles=starter_rules.ROLES,
    permissions=starter_rules.EDITION_PERMISSIONS,
    limits=starter_rules.LIMITS,
    tables=starter_catalogue.TABLES,
    routers=(notes_routes.router, assistant_routes.router, offboarding.router),
    retention=(approvals.purge_expired,),
    member_recovery_months=1,
    prepare_member_purge=offboarding.prepare_member_purge,
    switches=(Switch("assistant_enabled"),),
    trash_kinds={
        "note": TrashKind(
            tables=("notes",), prepare=notes_db.prepare_restore_note, can_access=notes_db.can_access_trash,
        ),
    },
    export=Export(scopes={"notes": notes_db.export_notes}),
    search=(SearchProvider(type="notes", search=notes_db.search_notes),),
    me_fields=_me_fields,
    resolve_entity=_resolve_entity,
    ai_capabilities=(SUGGEST_ACTIONS_CAPABILITY,),
    ai_pipelines=(SUGGEST_ACTIONS_PIPELINE,),
)

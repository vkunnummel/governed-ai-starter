"""Starter edition roles, permissions, and limits."""

from __future__ import annotations

from governed_core.registry import MANAGED, MANAGER, OWNER, OWNER_ONLY, Limits, Role

EDITION_PERMISSIONS: frozenset[str] = frozenset({
    "manage_notes",
    "use_assistant",
})

_EDITOR_PERMS: frozenset[str] = frozenset({
    "manage_members",
    "manage_settings",
    "export_data",
    "manage_notes",
    "use_assistant",
})

ROLES: tuple[Role, ...] = (
    Role("owner", OWNER, _EDITOR_PERMS | OWNER_ONLY),
    Role("editor", MANAGER, _EDITOR_PERMS),
    # Managed accounts are read-only viewers of shared workspace notes,
    # never hold core admin or write permissions, and never hold AI permissions.
    Role("managed", MANAGED, frozenset()),
)

LIMITS = Limits(max_members=25, max_managed=10)
MAX_NOTES_PER_GROUP = 1000
MAX_NOTE_CHARS = 6_000

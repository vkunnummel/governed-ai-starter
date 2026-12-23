"""Starter edition table catalogue (all tenant tables enforce FORCE ROW LEVEL SECURITY)."""

from __future__ import annotations

from governed_metamodel.data import TableSpec

TABLES: dict[str, TableSpec] = {
    "ai_previews": TableSpec(
        name="ai_previews",
        scope="tenant",
        purpose="Prevent reuse or alteration of a reviewed AI request",
        plain=("group_id", "expires_at"),
        secret=("binding_hash",),
        export=False,
        kept="Single use, expires after five minutes. Hourly cleanup removes unused expired references.",
    ),
    "notes": TableSpec(
        name="notes",
        scope="tenant",
        purpose="Workspace notes and encrypted member IDs and sensitivity levels for AI consent checks",
        plain=(
            "id", "group_id", "owner_id", "visibility", "revision",
            "created_at", "updated_at",
        ),
        encrypted={"title": "text", "body": "text", "tags": "json", "consent_history": "json"},
        owner_column="owner_id",
        export=True,
        export_scope="notes",
        kept=(
            "Consent history stays with the note, including IDs of former members. "
            "Ordinary deletion uses seven-day trash. Team notes survive removal. "
            "Private notes expire one calendar month after member removal."
        ),
    ),
}

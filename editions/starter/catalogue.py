"""Starter edition table catalogue (all tenant tables enforce FORCE ROW LEVEL SECURITY)."""

from __future__ import annotations

from governed_metamodel.data import TableSpec

TABLES: dict[str, TableSpec] = {
    "notes": TableSpec(
        name="notes",
        scope="tenant",
        purpose="Encrypted workspace notes",
        plain=("id", "group_id", "owner_id", "visibility", "created_at", "updated_at"),
        encrypted={"title": "text", "body": "text", "tags": "json"},
        owner_column="owner_id",
        export=True,
        export_scope="notes",
        kept="until deleted (7-day undo trash)",
    ),
}

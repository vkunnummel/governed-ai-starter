"""Metadata-driven, fail-closed DataContext resolver for core/ai/ (Seam B).

Works for ANY edition and custom sensitivity lattice without domain hardcoding:
1. Reads TableSpec metadata (owner_column, subject_columns, default_sensitivity)
   under PostgreSQL FORCE RLS.
2. Monotonically unions the edition's optional ``resolve_entity(table, row_id, me, conn)``
   hook when registered for custom sharing/visibility tables (never allowing a hook
   to drop catalogue-declared owners/subjects or downgrade sensitivity to external).
3. Always enforces the fail-closed floor: any MANAGED or unknown subject (or
   ownerless row in a tenant with MANAGED members) maps to ``edition.lattice_levels.restricted``.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from governed_metamodel.policy import DataContext

from governed_core import catalogue, db, registry, roles, web


@dataclass(frozen=True)
class EntityRef:
    """Reference to one tenant-scoped database row included in an AI request."""

    table: str
    row_id: UUID


def _default_resolve_row(table: str, row_id: UUID, group_id: UUID, conn: Any) -> tuple[set[str], set[str]]:
    from psycopg import sql

    spec = catalogue.TABLES.get(table)
    if spec is None or spec.scope != "tenant":
        raise web.ApiError(400, "invalid_entity", f"Table {table!r} is not a tenant table")

    cols = ["id"]
    if spec.owner_column and spec.owner_column not in cols:
        cols.append(spec.owner_column)
    for col in spec.subject_columns:
        if col not in cols:
            cols.append(col)

    id_col = "id"
    group_col = "group_id" if "group_id" in spec.columns else "id"
    query = sql.SQL("SELECT {} FROM {} WHERE {} = %s AND {} = %s").format(
        sql.SQL(", ").join(sql.Identifier(c) for c in cols),
        sql.Identifier(table),
        sql.Identifier(id_col),
        sql.Identifier(group_col),
    )
    row = conn.execute(query, (row_id, group_id)).fetchone()
    if row is None:
        raise web.not_found("Entity")

    subjects: set[str] = set()
    if spec.owner_column and row.get(spec.owner_column) is not None:
        subjects.add(str(row[spec.owner_column]))
    for col in spec.subject_columns:
        if row.get(col) is not None:
            subjects.add(str(row[col]))
    levels: set[str] = set()
    if spec.default_sensitivity:
        levels.add(spec.default_sensitivity)
    return subjects, levels


def resolve_data_context(
    me: dict[str, Any],
    *,
    entities: Sequence[EntityRef] = (),
    external_only: bool = False,
    conn: Any = None,
) -> DataContext:
    """Authoritatively derive a fail-closed M2 DataContext from DB state under RLS."""
    ed = registry.edition()
    lvls = ed.lattice_levels
    actor_id = str(me["id"])
    actor_role = str(me["role"])
    group_id = me["group_id"]

    if external_only:
        if entities:
            raise web.ApiError(400, "external_only_violation", "External-only capability cannot bind tenant rows")
        return DataContext(
            actor_id=actor_id,
            actor_role=actor_role,
            subject_ids=frozenset(),
            sensitivity_levels=frozenset({lvls.external}),
            is_external_only=True,
        )

    all_subjects: set[str] = set()
    all_levels: set[str] = set()

    with db.connect(group_id, conn=conn) as c:
        member_rows = c.execute(
            "SELECT id, role, removed_at FROM members WHERE group_id = %s",
            (group_id,),
        ).fetchall()
        member_by_id = {str(r["id"]): r for r in member_rows}
        has_managed = any(roles.is_managed(r["role"]) for r in member_rows)
        floor_level = lvls.restricted if has_managed else lvls.shared

        if not entities:
            all_subjects.add(actor_id)
            all_levels.add(lvls.personal)
        else:
            for ref in entities:
                row_subjects, row_levels = _default_resolve_row(ref.table, ref.row_id, group_id, c)
                if any(
                    rlvl == lvls.external
                    or (
                        lvls.external in ed.lattice.levels
                        and rlvl in ed.lattice.levels
                        and ed.lattice.dominates(lvls.external, rlvl)
                    )
                    for rlvl in row_levels
                ):
                    raise RuntimeError(
                        f"Tenant table {ref.table!r} cannot use external default_sensitivity {lvls.external!r}"
                    )
                custom = ed.resolve_entity(ref.table, ref.row_id, me, c) if ed.resolve_entity else None
                if custom is not None:
                    if not custom.visible:
                        raise web.not_found("Entity")
                    for clvl in custom.sensitivity_levels:
                        if (
                            clvl not in ed.lattice.levels
                            or clvl == lvls.external
                            or (
                                lvls.external in ed.lattice.levels
                                and ed.lattice.dominates(lvls.external, clvl)
                            )
                        ):
                            raise RuntimeError(
                                f"Edition resolve_entity returned invalid tenant sensitivity level {clvl!r}"
                            )
                    row_subjects |= set(custom.subject_ids)
                    row_levels |= set(custom.sensitivity_levels)

                all_subjects.update(row_subjects)
                all_levels.update(row_levels)
                if not row_subjects:
                    all_levels.add(floor_level)

        consentable: set[str] = set()
        for sid in all_subjects:
            mrow = member_by_id.get(sid)
            if mrow is None or roles.is_managed(mrow["role"]):
                # Unknown or managed subject -> fail-closed top floor level.
                all_levels.add(lvls.restricted)
            else:
                consentable.add(sid)

        # Always add Core's subject-derived baseline so TableSpec.default_sensitivity
        # or resolve_entity can only tighten sensitivity via lattice join, never lower it.
        if all_subjects == {actor_id}:
            all_levels.add(lvls.personal)
        elif len(all_subjects) > 1 or (all_subjects and actor_id not in all_subjects):
            all_levels.add(lvls.shared)
        else:
            all_levels.add(floor_level)

    return DataContext(
        actor_id=actor_id,
        actor_role=actor_role,
        subject_ids=frozenset(all_subjects),
        sensitivity_levels=frozenset(all_levels),
        is_external_only=False,
        consentable_subject_ids=frozenset(consentable),
    )

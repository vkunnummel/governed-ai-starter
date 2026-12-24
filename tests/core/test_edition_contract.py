"""Dedicated unit tests for custom-edition startup and runtime contract guards."""

from __future__ import annotations

import uuid
from contextlib import nullcontext

import pytest
from governed_core import regions, registry
from governed_core.regions import Region
from governed_metamodel import (
    AICapability,
    Authority,
    CapabilityRole,
    SensitivityLattice,
    StrictModel,
    TableSpec,
)

BASE_ROLES = (
    registry.Role("owner", registry.OWNER, registry.CORE_PERMISSIONS),
    registry.Role("member", registry.PARTICIPANT, frozenset()),
)


class _DraftOut(StrictModel):
    summary: str


def test_edition_cannot_override_core_regions():
    """Editions may add custom named regions, but can never override Core's built-in regions."""
    wide_eu = Region(name="eu_example", allowed_regions=frozenset({"eu_example", "outside_region"}))
    bad_ed = registry.Edition(
        name="bad_reg", group_type="workspace", roles=BASE_ROLES, regions={"eu_example": wide_eu}
    )
    assert any("collides with core region" in p for p in registry.problems(bad_ed))
    with pytest.raises(ValueError, match="cannot override core regions"):
        regions.get("eu_example", extra_regions={"eu_example": wide_eu})

    custom = Region(name="custom_eu", allowed_regions=frozenset({"custom_eu"}))
    ok_ed = registry.Edition(
        name="ok_reg", group_type="workspace", roles=BASE_ROLES, regions={"custom_eu": custom}
    )
    assert not registry.problems(ok_ed)
    assert regions.get("custom_eu", extra_regions=ok_ed.regions) == custom


def test_lattice_levels_must_rise_from_external_to_restricted():
    """Startup rejects non-monotonic lattice_levels (must satisfy external < personal <= shared <= restricted)."""
    # Collapsing personal and shared to external would let tenant rows evade Core's floor.
    flat_external = registry.Edition(
        name="flat_ext",
        group_type="workspace",
        roles=BASE_ROLES,
        lattice_levels=registry.LatticeLevels(
            external="external", personal="external", shared="external", restricted="restricted"
        ),
    )
    assert any("must strictly dominate" in p for p in registry.problems(flat_external))

    # Setting shared below personal (e.g. shared == external) must fail.
    low_shared = registry.Edition(
        name="low_shared",
        group_type="workspace",
        roles=BASE_ROLES,
        lattice_levels=registry.LatticeLevels(
            external="external", personal="personal", shared="external", restricted="restricted"
        ),
    )
    assert any("lattice_levels.shared" in p for p in registry.problems(low_shared))

    # Inverting restricted < shared must fail.
    inverted_top = registry.Edition(
        name="inv_top",
        group_type="workspace",
        roles=BASE_ROLES,
        lattice_levels=registry.LatticeLevels(
            external="external", personal="personal", shared="restricted", restricted="shared"
        ),
    )
    assert any("lattice_levels.restricted" in p for p in registry.problems(inverted_top))

    # Incomparable branches (diamond lattice where personal and shared are unordered) must fail.
    diamond = SensitivityLattice(
        levels=frozenset({"external", "branch_a", "branch_b", "restricted"}),
        edges=frozenset(
            {
                ("external", "branch_a"),
                ("external", "branch_b"),
                ("branch_a", "restricted"),
                ("branch_b", "restricted"),
            }
        ),
    )
    diamond_ed = registry.Edition(
        name="diamond_bad",
        group_type="workspace",
        roles=BASE_ROLES,
        lattice=diamond,
        lattice_levels=registry.LatticeLevels(
            external="external", personal="branch_a", shared="branch_b", restricted="restricted"
        ),
    )
    assert any("lattice_levels.shared" in p for p in registry.problems(diamond_ed))

    # Compact 3-level lattice where external < internal == internal < restricted is valid.
    compact = SensitivityLattice(
        levels=frozenset({"external", "internal", "restricted"}),
        edges=frozenset({("external", "internal"), ("internal", "restricted")}),
    )
    compact_ed = registry.Edition(
        name="compact_ok",
        group_type="workspace",
        roles=BASE_ROLES,
        lattice=compact,
        lattice_levels=registry.LatticeLevels(
            external="external", personal="internal", shared="internal", restricted="restricted"
        ),
    )
    assert not registry.problems(compact_ed)


def test_tenant_table_cannot_declare_external_default_sensitivity():
    """Tenant tables cannot declare default_sensitivity at or below lattice_levels.external."""
    ext_diary = TableSpec(
        name="diary",
        scope="tenant",
        purpose="Entries",
        plain=("id", "group_id", "owner_id"),
        encrypted={"body": "text"},
        owner_column="owner_id",
        export=False,
        default_sensitivity="external",
    )
    bad_ed = registry.Edition(
        name="bad_sens", group_type="workspace", roles=BASE_ROLES, tables={"diary": ext_diary}
    )
    assert any("cannot use external default_sensitivity" in p for p in registry.problems(bad_ed))

    # Custom level strictly below external is also rejected.
    sub_lattice = SensitivityLattice(
        levels=frozenset({"untrusted", "external", "personal", "shared", "restricted"}),
        edges=frozenset(
            {
                ("untrusted", "external"),
                ("external", "personal"),
                ("personal", "shared"),
                ("shared", "restricted"),
            }
        ),
    )
    sub_diary = TableSpec(
        name="diary",
        scope="tenant",
        purpose="Entries",
        plain=("id", "group_id", "owner_id"),
        encrypted={"body": "text"},
        owner_column="owner_id",
        export=False,
        default_sensitivity="untrusted",
    )
    sub_ed = registry.Edition(
        name="sub_sens",
        group_type="workspace",
        roles=BASE_ROLES,
        lattice=sub_lattice,
        tables={"diary": sub_diary},
    )
    assert any("cannot use external default_sensitivity" in p for p in registry.problems(sub_ed))

    strict_diary = TableSpec(
        name="diary",
        scope="tenant",
        purpose="Entries",
        plain=("id", "group_id", "owner_id"),
        encrypted={"body": "text"},
        owner_column="owner_id",
        export=False,
        default_sensitivity="restricted",
    )
    ok_ed = registry.Edition(
        name="ok_sens", group_type="workspace", roles=BASE_ROLES, tables={"diary": strict_diary}
    )
    assert not registry.problems(ok_ed)


def test_resolve_data_context_cannot_lower_sensitivity_below_core_floor(monkeypatch):
    """Core's subject-derived floor always participates in lattice join and can only be tightened."""
    from governed_core import db as core_db
    from governed_core.ai import resolver

    gid, actor_id, colleague_id, row_id = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    members = [
        {"id": actor_id, "role": "owner", "removed_at": None},
        {"id": colleague_id, "role": "member", "removed_at": None},
    ]

    class FakeConn:
        def execute(self, *_a, **_kw):
            return self

        def fetchall(self):
            return members

    ed = registry.Edition(
        name="sens_test",
        group_type="workspace",
        roles=BASE_ROLES,
        resolve_entity=lambda _t, _r, _m, _c: registry.ResolvedEntity(
            visible=True, subject_ids=frozenset(), sensitivity_levels=frozenset({"personal"})
        ),
    )
    monkeypatch.setattr(registry, "_active", ed)
    monkeypatch.setattr(core_db, "connect", lambda *_a, **_kw: nullcontext(FakeConn()))

    # Colleague's row labeled "public" (plus resolve_entity returning "personal") joins to >= "shared".
    monkeypatch.setattr(resolver, "_default_resolve_row", lambda *_a: ({str(colleague_id)}, {"public"}))
    ctx = resolver.resolve_data_context(
        {"id": actor_id, "role": "owner", "group_id": gid},
        entities=[resolver.EntityRef("diary", row_id)],
    )
    assert ed.lattice.join_all(ctx.sensitivity_levels) == "shared"

    # Tightening (default_sensitivity="restricted" on actor's own row) still tightens to "restricted".
    monkeypatch.setattr(resolver, "_default_resolve_row", lambda *_a: ({str(actor_id)}, {"restricted"}))
    tight_ctx = resolver.resolve_data_context(
        {"id": actor_id, "role": "owner", "group_id": gid},
        entities=[resolver.EntityRef("diary", row_id)],
    )
    assert ed.lattice.join_all(tight_ctx.sensitivity_levels) == "restricted"

    # Defense-in-depth: runtime also rejects external sensitivity from TableSpec or resolve_entity.
    monkeypatch.setattr(resolver, "_default_resolve_row", lambda *_a: ({str(colleague_id)}, {"external"}))
    with pytest.raises(RuntimeError, match="cannot use external default_sensitivity"):
        resolver.resolve_data_context(
            {"id": actor_id, "role": "owner", "group_id": gid},
            entities=[resolver.EntityRef("diary", row_id)],
        )

    bad_hook_ed = registry.Edition(
        name="bad_hook",
        group_type="workspace",
        roles=BASE_ROLES,
        resolve_entity=lambda _t, _r, _m, _c: registry.ResolvedEntity(
            visible=True, subject_ids=frozenset(), sensitivity_levels=frozenset({"external"})
        ),
    )
    monkeypatch.setattr(registry, "_active", bad_hook_ed)
    monkeypatch.setattr(resolver, "_default_resolve_row", lambda *_a: ({str(colleague_id)}, {"personal"}))
    with pytest.raises(RuntimeError, match="invalid tenant sensitivity level"):
        resolver.resolve_data_context(
            {"id": actor_id, "role": "owner", "group_id": gid},
            entities=[resolver.EntityRef("diary", row_id)],
        )


def test_edition_export_scopes_must_cover_exportable_tables():
    """Exportable edition tables require a collector in edition.export.scopes, and unused scopes fail."""
    core_scope_diary = TableSpec(
        name="diary",
        scope="tenant",
        purpose="Private entries",
        plain=("id", "group_id", "owner_id"),
        encrypted={"body": "text"},
        owner_column="owner_id",
        export=True,
        export_scope="tenant",
    )
    bad_export_ed = registry.Edition(
        name="bad_exp", group_type="workspace", roles=BASE_ROLES, tables={"diary": core_scope_diary}
    )
    assert any("no collector in edition.export.scopes" in p for p in registry.problems(bad_export_ed))

    orphan_scope_ed = registry.Edition(
        name="orphan_exp",
        group_type="workspace",
        roles=BASE_ROLES,
        export=registry.Export(scopes={"orphan": lambda _c, _m: []}),
    )
    assert any("without an exportable edition table" in p for p in registry.problems(orphan_scope_ed))

    good_diary = TableSpec(
        name="diary",
        scope="tenant",
        purpose="Private entries",
        plain=("id", "group_id", "owner_id"),
        encrypted={"body": "text"},
        owner_column="owner_id",
        export=True,
        export_scope="diary",
    )
    good_ed = registry.Edition(
        name="good_exp",
        group_type="workspace",
        roles=BASE_ROLES,
        tables={"diary": good_diary},
        export=registry.Export(scopes={"diary": lambda _c, _m: []}),
    )
    assert not registry.problems(good_ed)


def test_undeclared_ai_permission_reports_capability_id():
    """Undeclared AI capability permissions report cap.id cleanly instead of raising AttributeError."""
    bad_cap = AICapability(
        id="draft_diary",
        role=CapabilityRole.ASSISTANT,
        authority=Authority.DRAFT,
        permission="undeclared_ai_perm",
        output_schema=_DraftOut,
    )
    bad_perm_ed = registry.Edition(
        name="bad_perm", group_type="workspace", roles=BASE_ROLES, ai_capabilities=(bad_cap,)
    )
    assert any("draft_diary" in p and "undeclared permission" in p for p in registry.problems(bad_perm_ed))

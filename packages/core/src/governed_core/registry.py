"""Edition extension contract, pure fail-closed startup validator, and M2 AppSpec projection."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from fastapi import APIRouter
from governed_metamodel.capabilities import AICapability
from governed_metamodel.lattice import (
    EXTERNAL,
    PERSONAL,
    RESTRICTED,
    SHARED,
    SensitivityLattice,
    default_lattice,
)
from governed_metamodel.pipeline import Pipeline
from governed_metamodel.policy import BackendSpec
from governed_metamodel.roles import RoleCategory, RoleSpec
from governed_metamodel.secret_files import IDENT_RE
from governed_metamodel.spec import AppSpec, validate_spec

from governed_core import catalogue, regions

OWNER = RoleCategory.OWNER.value
MANAGER = RoleCategory.MANAGER.value
MANAGED = RoleCategory.MANAGED.value
PARTICIPANT = RoleCategory.PARTICIPANT.value
CATEGORIES: frozenset[str] = frozenset({OWNER, MANAGER, MANAGED, PARTICIPANT})

# Alias kept for ergonomic edition definitions; Role IS M2 RoleSpec (zero duplicate wrapper).
Role = RoleSpec

OWNER_ONLY: frozenset[str] = frozenset({
    "delete_group",
    "remove_members",
    "undo_deletions",
})
CORE_PERMISSIONS: frozenset[str] = OWNER_ONLY | frozenset({
    "manage_members",
    "manage_settings",
    "export_data",
})

_SWITCH_RE = re.compile(r"^[a-z][a-z0-9_]{1,35}$")
_ORIGIN_RE = re.compile(r"^https://[a-z0-9-]+(\.[a-z0-9-]+)+(:\d{2,5})?$")
SELF_FEATURES: frozenset[str] = frozenset({"camera", "microphone"})


@dataclass(frozen=True)
class Limits:
    max_members: int = 50
    max_managed: int = 20


@dataclass(frozen=True)
class Switch:
    setting: str


@dataclass(frozen=True)
class TrashKind:
    tables: tuple[str, ...]
    prepare: Callable[[Any, dict[str, Any]], None] | None = None
    # Optional per-snapshot authorization for both listing and restoring a record.
    can_access: Callable[[dict[str, Any], dict[str, Any]], bool] | None = None


@dataclass(frozen=True)
class Export:
    scopes: dict[str, Callable[[Any, dict[str, Any]], list[dict[str, Any]]]] = field(default_factory=dict)
    readme: Callable[[dict[str, Any]], str] | None = None


@dataclass(frozen=True)
class SearchProvider:
    type: str
    search: Callable[[Any, dict[str, Any], str], list[dict[str, Any]]]
    permission: str | None = None


@dataclass(frozen=True)
class Headers:
    frame_src: tuple[str, ...] = ()
    connect_src: tuple[str, ...] = ()
    img_src: tuple[str, ...] = ()
    font_src: tuple[str, ...] = ()
    allow_self: tuple[str, ...] = ()


@dataclass(frozen=True)
class LatticeLevels:
    """Semantic level mapping allowing editions with custom lattices (e.g. CLINICAL_LATTICE) to bind core seams."""

    external: str = EXTERNAL
    personal: str = PERSONAL
    shared: str = SHARED
    restricted: str = RESTRICTED


@dataclass(frozen=True)
class ResolvedEntity:
    """Result returned by an edition's optional ``resolve_entity`` hook (Seam B)."""

    visible: bool
    subject_ids: frozenset[str]
    sensitivity_levels: frozenset[str] = frozenset()


EntityResolver = Callable[[str, UUID, dict[str, Any], Any], ResolvedEntity | None]
BackendFactory = Callable[[regions.Region, "Edition"], tuple[BackendSpec, ...]]


@dataclass(frozen=True)
class Edition:
    """Declarative M1 edition registered into governed_core at startup."""

    name: str
    group_type: str
    roles: tuple[RoleSpec, ...]
    permissions: frozenset[str] = frozenset()
    owner_only_permissions: frozenset[str] = OWNER_ONLY
    roster_permission: str | None = None
    passphrase_auth_enabled: bool = True
    limits: Limits = field(default_factory=Limits)
    lattice: SensitivityLattice = field(default_factory=default_lattice)
    lattice_levels: LatticeLevels = field(default_factory=LatticeLevels)
    regions: Mapping[str, regions.Region] = field(default_factory=dict)
    backends: BackendFactory | None = None
    tables: dict[str, catalogue.TableSpec] = field(default_factory=dict)
    routers: tuple[APIRouter, ...] = ()
    switches: tuple[Switch, ...] = ()
    trash_kinds: dict[str, TrashKind] = field(default_factory=dict)
    export: Export = field(default_factory=Export)
    search: tuple[SearchProvider, ...] = ()
    me_fields: Callable[[dict[str, Any], dict[str, bool], Any], dict[str, Any]] | None = None
    resolve_entity: EntityResolver | None = None
    retention: tuple[Callable[[UUID, Any], None], ...] = ()
    headers: Headers = field(default_factory=Headers)
    ai_capabilities: tuple[AICapability, ...] = ()
    ai_pipelines: tuple[Pipeline, ...] = ()
    # None preserves the core's default day-based member recovery window.
    member_recovery_months: int | None = None
    # Resolve edition records for locked, expired members. Return IDs to retain.
    prepare_member_purge: Callable[[UUID, list[UUID], Any], set[UUID]] | None = None

    @property
    def owner_role(self) -> str:
        for role in self.roles:
            if role.category == RoleCategory.OWNER:
                return role.name
        raise RuntimeError(f"Edition {self.name!r} defines no OWNER role")


_active: Edition | None = None


def to_metamodel_spec(
    ed: Edition,
    *,
    backends: Sequence[BackendSpec] = (),
    active_region: regions.Region | None = None,
) -> AppSpec:
    reg = active_region or regions.active()
    cat = catalogue.compose_catalogue(ed.tables, frozenset(ed.export.scopes.keys()))
    role_map = {r.name: r for r in ed.roles}
    return AppSpec(
        name=ed.name,
        lattice=ed.lattice,
        catalogue=cat,
        roles=role_map,
        floor=reg.to_jurisdiction_floor(ed.lattice),
        backends=tuple(backends),
        capabilities=ed.ai_capabilities,
        pipelines=ed.ai_pipelines,
        baseline_floor=regions.FLOOR.to_jurisdiction_floor(ed.lattice),
    )


def problems(
    ed: Edition,
    *,
    backends: Sequence[BackendSpec] = (),
    active_region: regions.Region | None = None,
) -> list[str]:
    """Pure fail-closed validator checking Edition + M2 AppSpec invariants without mutating global state."""
    issues: list[str] = []
    if not ed.name or not re.match(r"^[a-z][a-z0-9_]{0,30}$", ed.name):
        issues.append(f"invalid edition name: {ed.name!r}")
    if not ed.group_type or not IDENT_RE.match(ed.group_type):
        issues.append(f"invalid edition group_type: {ed.group_type!r}")
    if ed.limits.max_members < 1:
        issues.append("limits.max_members must be >= 1")
    if ed.member_recovery_months is not None and (
        type(ed.member_recovery_months) is not int or ed.member_recovery_months < 1
    ):
        issues.append("member_recovery_months must be a positive integer")
    if ed.limits.max_managed < 0 or ed.limits.max_managed > ed.limits.max_members:
        issues.append("limits.max_managed must be between 0 and limits.max_members")

    lvls = ed.lattice_levels
    missing_levels: set[str] = set()
    for label, lvl in (
        ("external", lvls.external),
        ("personal", lvls.personal),
        ("shared", lvls.shared),
        ("restricted", lvls.restricted),
    ):
        if lvl not in ed.lattice.levels:
            missing_levels.add(label)
            issues.append(f"lattice_levels.{label} ({lvl!r}) is not in edition lattice")
    if not missing_levels:
        if lvls.personal == lvls.external or not ed.lattice.dominates(lvls.personal, lvls.external):
            issues.append(
                f"lattice_levels.personal ({lvls.personal!r}) must strictly dominate "
                f"lattice_levels.external ({lvls.external!r})"
            )
        if not ed.lattice.dominates(lvls.shared, lvls.personal):
            issues.append(
                f"lattice_levels.shared ({lvls.shared!r}) must dominate "
                f"lattice_levels.personal ({lvls.personal!r})"
            )
        if not ed.lattice.dominates(lvls.restricted, lvls.shared):
            issues.append(
                f"lattice_levels.restricted ({lvls.restricted!r}) must dominate "
                f"lattice_levels.shared ({lvls.shared!r})"
            )

    if not ed.owner_only_permissions.issubset(CORE_PERMISSIONS | ed.permissions):
        issues.append("owner_only_permissions must be declared in CORE_PERMISSIONS or edition.permissions")
    if "delete_group" not in ed.owner_only_permissions:
        issues.append("'delete_group' must remain in owner_only_permissions")

    all_perms = CORE_PERMISSIONS | ed.permissions
    if ed.roster_permission is not None and ed.roster_permission not in all_perms:
        issues.append(f"roster_permission {ed.roster_permission!r} is not a declared permission")

    role_names: set[str] = set()
    owner_roles = 0
    for role in ed.roles:
        if role.name in role_names:
            issues.append(f"duplicate role name: {role.name!r}")
        role_names.add(role.name)
        if role.category == RoleCategory.OWNER:
            owner_roles += 1
        elif role.permissions & ed.owner_only_permissions:
            issues.append(f"non-OWNER role {role.name!r} cannot hold owner_only_permissions")
        if role.category == RoleCategory.MANAGED and (role.permissions & CORE_PERMISSIONS):
            issues.append(f"MANAGED role {role.name!r} cannot hold core permissions")
        if unknown := role.permissions - all_perms:
            issues.append(f"role {role.name!r} references undeclared permissions: {sorted(unknown)}")
    if owner_roles < 1:
        issues.append("edition must define at least one role with RoleCategory.OWNER")

    if scope_clash := set(ed.export.scopes) & catalogue.CORE_EXPORT_SCOPES:
        issues.append(f"edition export.scopes collide with core scopes: {sorted(scope_clash)}")

    exported_edition_scopes: set[str] = set()
    for tname, tspec in ed.tables.items():
        if tname in catalogue.CORE_TABLES:
            issues.append(f"edition table {tname!r} collides with core table")
        if tname != tspec.name:
            issues.append(f"edition table key {tname!r} does not match TableSpec.name {tspec.name!r}")
        if tspec.scope == "tenant" and tspec.default_sensitivity is not None and (
            tspec.default_sensitivity == lvls.external
            or (
                lvls.external in ed.lattice.levels
                and tspec.default_sensitivity in ed.lattice.levels
                and ed.lattice.dominates(lvls.external, tspec.default_sensitivity)
            )
        ):
            issues.append(
                f"tenant edition table {tname!r} cannot use external default_sensitivity "
                f"{tspec.default_sensitivity!r}"
            )
        if tspec.export:
            if tspec.export_scope not in ed.export.scopes:
                issues.append(
                    f"edition table {tname!r} is marked export=True but export_scope "
                    f"{tspec.export_scope!r} has no collector in edition.export.scopes"
                )
            else:
                exported_edition_scopes.add(tspec.export_scope)
    if unused_export_scopes := sorted(set(ed.export.scopes) - exported_edition_scopes):
        issues.append(
            f"edition export.scopes without an exportable edition table: {unused_export_scopes}"
        )

    for kind_name, tkind in ed.trash_kinds.items():
        if not IDENT_RE.match(kind_name):
            issues.append(f"invalid trash kind name: {kind_name!r}")
        if not tkind.tables:
            issues.append(f"trash kind {kind_name!r} must declare at least one table")
        for tbl in tkind.tables:
            tspec = ed.tables.get(tbl)
            if tspec is None or tspec.scope != "tenant":
                issues.append(f"trash kind {kind_name!r} references non-edition tenant table {tbl!r}")

    seen_switches: set[str] = set()
    for sw in ed.switches:
        if not _SWITCH_RE.match(sw.setting):
            issues.append(f"invalid switch name: {sw.setting!r}")
        if sw.setting in seen_switches:
            issues.append(f"duplicate switch name: {sw.setting!r}")
        seen_switches.add(sw.setting)

    seen_search: set[str] = set()
    for sp in ed.search:
        if not IDENT_RE.match(sp.type):
            issues.append(f"invalid search provider type: {sp.type!r}")
        if sp.type in seen_search:
            issues.append(f"duplicate search provider type: {sp.type!r}")
        seen_search.add(sp.type)
        if sp.permission is not None and sp.permission not in all_perms:
            issues.append(f"search provider {sp.type!r} uses undeclared permission {sp.permission!r}")

    for cap in ed.ai_capabilities:
        if cap.permission not in all_perms:
            issues.append(f"AI capability {cap.id!r} uses undeclared permission {cap.permission!r}")

    for directive, origins in (
        ("frame_src", ed.headers.frame_src),
        ("connect_src", ed.headers.connect_src),
        ("img_src", ed.headers.img_src),
        ("font_src", ed.headers.font_src),
    ):
        for src in origins:
            if not _ORIGIN_RE.match(src):
                issues.append(f"invalid {directive} origin: {src!r}")
    if unknown_feat := set(ed.headers.allow_self) - SELF_FEATURES:
        issues.append(f"unsupported Permissions-Policy features: {sorted(unknown_feat)}")

    for rkey, reg_def in ed.regions.items():
        if rkey in regions.REGIONS:
            issues.append(f"edition region {rkey!r} collides with core region")
        if rkey != reg_def.name:
            issues.append(f"edition region key {rkey!r} does not match Region.name {reg_def.name!r}")
        issues.extend(regions.floor_problems(reg_def, lattice=ed.lattice))

    reg = active_region or (regions.active() if regions._active is not None else regions.STRICT_DEFAULT)
    issues.extend(regions.floor_problems(reg, lattice=ed.lattice))
    reg_floor = reg.to_jurisdiction_floor(ed.lattice)
    if ed.lattice_levels.restricted in ed.lattice.levels and ed.lattice_levels.restricted not in reg_floor.floor_locked_levels:
        issues.append(
            f"lattice_levels.restricted ({ed.lattice_levels.restricted!r}) must be floor-locked in region {reg.name!r}"
        )

    if not issues:
        spec = to_metamodel_spec(ed, backends=backends, active_region=reg)
        issues.extend(validate_spec(spec))

    return issues


def install(
    ed: Edition,
    *,
    backends: Sequence[BackendSpec] = (),
    active_region: regions.Region | None = None,
) -> Edition:
    global _active
    if errs := problems(ed, backends=backends, active_region=active_region):
        raise ValueError("Invalid edition configuration:\n- " + "\n- ".join(errs))
    catalogue.install(ed.tables, frozenset(ed.export.scopes.keys()))
    _active = ed
    return ed


def edition() -> Edition:
    if _active is None:
        raise RuntimeError("No edition installed; call registry.install(edition) via create_app()")
    return _active

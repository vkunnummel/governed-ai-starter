"""Role categories, role specifications, and jurisdiction floors (region-as-data).

``MANAGED`` roles (supervised or non-consenting accounts) can never hold AI
permissions. ``JurisdictionFloor`` encodes regional and legal invariants as pure
data: floor-locked sensitivity levels (which can never leave regional or local
server backends regardless of consent) and allowed regional sovereignty pools.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from governed_metamodel.lattice import SensitivityLattice
from governed_metamodel.secret_files import validate_ident


class RoleCategory(StrEnum):
    """Domain-neutral role categories."""

    OWNER = "owner"
    MANAGER = "manager"
    MANAGED = "managed"
    PARTICIPANT = "participant"


@dataclass(frozen=True)
class RoleSpec:
    """A concrete role mapped to one of the four M2 role categories."""

    name: str
    category: RoleCategory | str
    permissions: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        validate_ident(self.name, "role name")
        cat = RoleCategory(self.category) if isinstance(self.category, str) else self.category
        if not isinstance(cat, RoleCategory):
            raise TypeError(f"invalid role category: {self.category!r}")
        object.__setattr__(self, "category", cat)
        perms = frozenset(self.permissions)
        for perm in perms:
            validate_ident(perm, f"permission on role {self.name!r}")
        object.__setattr__(self, "permissions", perms)


@dataclass(frozen=True)
class JurisdictionFloor:
    """Region-as-data legal and privacy floor.

    ``floor_locked_levels`` names sensitivity levels that may NEVER leave
    local or in-region server backends regardless of user consent (for example
    ``restricted`` or ``phi``).
    """

    region_id: str
    floor_locked_levels: frozenset[str]
    allowed_regions: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        validate_ident(self.region_id, "region_id")
        locked = frozenset(self.floor_locked_levels)
        allowed = frozenset(self.allowed_regions) if self.allowed_regions else frozenset({self.region_id})
        for reg in allowed:
            validate_ident(reg, "allowed_regions entry")
        if self.region_id not in allowed:
            raise ValueError(f"region_id {self.region_id!r} must be included in allowed_regions")

        object.__setattr__(self, "floor_locked_levels", locked)
        object.__setattr__(self, "allowed_regions", allowed)

    def validate_against_lattice(self, lattice: SensitivityLattice) -> list[str]:
        """Verify floor_locked_levels exist in ``lattice`` and are upward-closed."""
        problems: list[str] = []
        for lvl in sorted(self.floor_locked_levels):
            if lvl not in lattice.levels:
                problems.append(
                    f"floor_locked_level {lvl!r} is not defined in sensitivity lattice"
                )
        if not problems and self.floor_locked_levels:
            closure = lattice.upper_closure(self.floor_locked_levels)
            missing = closure - self.floor_locked_levels
            if missing:
                problems.append(
                    f"floor_locked_levels must be upward-closed in the lattice; missing {sorted(missing)}"
                )
        return problems

    def is_at_least_as_strict_as(self, baseline: JurisdictionFloor) -> bool:
        """Return True iff this floor never weakens ``baseline``."""
        if not baseline.floor_locked_levels.issubset(self.floor_locked_levels):
            return False
        if self.region_id in baseline.allowed_regions or len(baseline.allowed_regions) > 1:
            return self.allowed_regions.issubset(baseline.allowed_regions)
        return True

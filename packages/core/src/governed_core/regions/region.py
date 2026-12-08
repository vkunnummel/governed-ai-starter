"""Region-as-data definitions projecting directly to M2 JurisdictionFloor."""

from __future__ import annotations

from dataclasses import dataclass

from governed_metamodel.lattice import RESTRICTED, SensitivityLattice
from governed_metamodel.roles import JurisdictionFloor


@dataclass(frozen=True)
class Region:
    """Declarative regional sovereignty and retention parameters.

    When ``floor_locked_levels`` is ``None``, the region automatically floor-locks
    ``lattice.top()`` (e.g. ``restricted`` on the default lattice, ``phi`` on a
    clinical lattice), keeping presets portable across custom edition lattices.
    """

    name: str
    activity_log_kept_days: int = 365
    floor_locked_levels: frozenset[str] | None = None
    allowed_regions: frozenset[str] = frozenset()

    def resolved_floor_locked(self, lattice: SensitivityLattice | None = None) -> frozenset[str]:
        if self.floor_locked_levels is not None:
            return frozenset(self.floor_locked_levels)
        if lattice is not None:
            return frozenset({lattice.top()})
        return frozenset({RESTRICTED})

    def to_jurisdiction_floor(self, lattice: SensitivityLattice | None = None) -> JurisdictionFloor:
        return JurisdictionFloor(
            region_id=self.name,
            floor_locked_levels=self.resolved_floor_locked(lattice),
            allowed_regions=self.allowed_regions,
        )

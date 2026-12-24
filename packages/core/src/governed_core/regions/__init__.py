"""Pluggable region presets (region-as-data, zero hardcoded deployment region)."""

from __future__ import annotations

import os
from collections.abc import Mapping

from governed_metamodel.lattice import SensitivityLattice, default_lattice

from governed_core.regions.region import Region

MIN_ACTIVITY_LOG_DAYS = 30
MAX_ACTIVITY_LOG_DAYS = 3650  # up to 10 years (supports 365d GDPR and 2190d HIPAA retention)

STRICT_DEFAULT = Region(
    name="strict_default",
    activity_log_kept_days=365,
)

EU_EXAMPLE = Region(
    name="eu_example",
    activity_log_kept_days=365,
)

MULTI_REGION_EXAMPLE = Region(
    name="multi_region",
    activity_log_kept_days=365,
    allowed_regions=frozenset({"multi_region", "eu_example"}),
)

# Platform baseline floor: regions must keep activity_log within [30, 3650] days
# and must always floor-lock at least the top sensitivity level of the active lattice.
FLOOR = Region(
    name="baseline",
    activity_log_kept_days=MAX_ACTIVITY_LOG_DAYS,
)

REGIONS: dict[str, Region] = {
    STRICT_DEFAULT.name: STRICT_DEFAULT,
    EU_EXAMPLE.name: EU_EXAMPLE,
    MULTI_REGION_EXAMPLE.name: MULTI_REGION_EXAMPLE,
}

_active: Region | None = None


def floor_problems(
    region: Region,
    floor: Region = FLOOR,
    *,
    lattice: SensitivityLattice | None = None,
) -> list[str]:
    problems: list[str] = []
    if region.activity_log_kept_days < MIN_ACTIVITY_LOG_DAYS:
        problems.append(
            f"region {region.name!r} retains activity_log for {region.activity_log_kept_days}d "
            f"(minimum: {MIN_ACTIVITY_LOG_DAYS}d)"
        )
    if region.activity_log_kept_days > floor.activity_log_kept_days:
        problems.append(
            f"region {region.name!r} retains activity_log for {region.activity_log_kept_days}d "
            f"(floor max: {floor.activity_log_kept_days}d)"
        )
    lat = lattice or default_lattice()
    try:
        m2_floor = region.to_jurisdiction_floor(lat)
        base_floor = floor.to_jurisdiction_floor(lat)
    except ValueError as exc:
        problems.append(str(exc))
        return problems
    problems.extend(m2_floor.validate_against_lattice(lat))
    if not m2_floor.is_at_least_as_strict_as(base_floor):
        problems.append(
            f"region {region.name!r} weakens baseline floor-locked levels: "
            f"missing {sorted(base_floor.floor_locked_levels - m2_floor.floor_locked_levels)}"
        )
    return problems


def get(
    name: str,
    *,
    extra_regions: Mapping[str, Region] | None = None,
    lattice: SensitivityLattice | None = None,
) -> Region:
    pool = dict(REGIONS)
    if extra_regions:
        if overlap := sorted(set(REGIONS) & set(extra_regions)):
            raise ValueError(f"Edition regions cannot override core regions: {overlap}")
        pool.update(extra_regions)
    if name not in pool:
        raise ValueError(f"Unknown REGION {name!r}; known: {', '.join(sorted(pool))}")
    region = pool[name]
    if probs := floor_problems(region, lattice=lattice):
        raise ValueError(f"Invalid REGION {name!r}: {'; '.join(probs)}")
    return region


def install(
    name: str,
    *,
    extra_regions: Mapping[str, Region] | None = None,
    lattice: SensitivityLattice | None = None,
) -> Region:
    global _active
    _active = get(name, extra_regions=extra_regions, lattice=lattice)
    return _active


def active() -> Region:
    if _active is not None:
        return _active
    return get(os.environ.get("REGION", STRICT_DEFAULT.name).strip() or STRICT_DEFAULT.name)

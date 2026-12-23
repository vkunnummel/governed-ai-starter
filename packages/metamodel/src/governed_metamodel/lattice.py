"""Finite join-semilattice for information-flow sensitivity classification.

Sensitivity levels form a partial order ``low <= high`` where information may
only flow upward (``can_flow(source, target)`` iff ``dominates(target, source)``).
Combining inputs uses ``join(...)`` (least upper bound), making accidental
sensitivity downgrades structurally impossible.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

# Default domain-neutral preset sensitivity levels (strictly ordered chain).
# Editions may construct custom SensitivityLattice instances (e.g. mapping
# restricted -> protected/phi/confidential) without changing policy math.
EXTERNAL = "external"
PUBLIC = "public"
PERSONAL = "personal"
SHARED = "shared"
RESTRICTED = "restricted"


@dataclass(frozen=True)
class SensitivityLattice:
    """Finite join-semilattice over named sensitivity levels.

    ``edges`` lists directed pairs ``(low, high)`` meaning ``low <= high``.
    Reflexivity and transitivity are closed automatically at construction time,
    and acyclicity + existence of a unique least upper bound (join) for every
    pair of levels are verified fail-closed.
    """

    levels: frozenset[str]
    edges: frozenset[tuple[str, str]]
    _ancestors: dict[str, frozenset[str]] = field(init=False, repr=False, compare=False)
    _joins: dict[tuple[str, str], str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        levels = frozenset(self.levels)
        edges = frozenset(self.edges)
        object.__setattr__(self, "levels", levels)
        object.__setattr__(self, "edges", edges)

        if not levels:
            raise ValueError("sensitivity lattice must contain at least one level")
        for lvl in levels:
            if not isinstance(lvl, str) or not lvl.strip():
                raise ValueError(f"invalid sensitivity level name: {lvl!r}")

        direct_up: dict[str, set[str]] = {lvl: set() for lvl in levels}
        for low, high in edges:
            if low not in levels or high not in levels:
                raise ValueError(f"edge ({low!r}, {high!r}) references unknown level")
            if low == high:
                raise ValueError(f"self-loop ({low!r}, {high!r}) is not allowed")
            direct_up[low].add(high)

        strict_up: dict[str, set[str]] = {}
        for lvl in levels:
            seen: set[str] = set()
            stack = list(direct_up[lvl])
            while stack:
                cur = stack.pop()
                if cur == lvl:
                    raise ValueError(f"sensitivity lattice contains a cycle involving {lvl!r}")
                if cur not in seen:
                    seen.add(cur)
                    stack.extend(direct_up[cur])
            strict_up[lvl] = seen

        ancestors = {lvl: frozenset(strict_up[lvl] | {lvl}) for lvl in levels}
        object.__setattr__(self, "_ancestors", ancestors)

        joins: dict[tuple[str, str], str] = {}
        for a in levels:
            for b in levels:
                upper_bounds = ancestors[a] & ancestors[b]
                if not upper_bounds:
                    raise ValueError(
                        f"sensitivity lattice has no upper bound for ({a!r}, {b!r})"
                    )
                minimals = [
                    u for u in upper_bounds
                    if all(v in ancestors[u] for v in upper_bounds)
                ]
                if len(minimals) != 1:
                    raise ValueError(
                        f"sensitivity lattice has no unique join for ({a!r}, {b!r}): {sorted(upper_bounds)}"
                    )
                joins[(a, b)] = minimals[0]
        object.__setattr__(self, "_joins", joins)

    def _check_level(self, level: str) -> None:
        if level not in self.levels:
            raise ValueError(f"unknown sensitivity level: {level!r}")

    def dominates(self, high: str, low: str) -> bool:
        """Return True iff ``low <= high`` (``high`` is at least as sensitive as ``low``)."""
        self._check_level(high)
        self._check_level(low)
        return high in self._ancestors[low]

    def can_flow(self, source: str, target: str) -> bool:
        """Return True iff data at ``source`` sensitivity may flow to a sink capped at ``target``."""
        return self.dominates(target, source)

    def join(self, *levels: str) -> str:
        """Return the least upper bound of one or more sensitivity levels."""
        if not levels:
            raise ValueError("join() requires at least one sensitivity level")
        for lvl in levels:
            self._check_level(lvl)
        acc = levels[0]
        for lvl in levels[1:]:
            acc = self._joins[(acc, lvl)]
        return acc

    def join_all(self, levels: Iterable[str]) -> str:
        """Return the least upper bound of an iterable of sensitivity levels."""
        return self.join(*tuple(levels))

    def upper_closure(self, levels: Iterable[str]) -> frozenset[str]:
        """Return all levels dominating any level in ``levels``."""
        out: set[str] = set()
        for lvl in levels:
            self._check_level(lvl)
            out.update(self._ancestors[lvl])
        return frozenset(out)

    def top(self) -> str:
        """Return the unique top (most sensitive) element of the lattice."""
        return self.join(*sorted(self.levels))


def default_lattice() -> SensitivityLattice:
    """Return the standard five-level sensitivity chain.

    ``external < public < personal < shared < restricted``
    """
    return SensitivityLattice(
        levels=frozenset({EXTERNAL, PUBLIC, PERSONAL, SHARED, RESTRICTED}),
        edges=frozenset({
            (EXTERNAL, PUBLIC),
            (PUBLIC, PERSONAL),
            (PERSONAL, SHARED),
            (SHARED, RESTRICTED),
        }),
    )

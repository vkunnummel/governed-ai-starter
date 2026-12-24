"""Application specification assembly and fail-closed startup verification.

``validate_spec()`` enforces M2 invariants at startup:
any broken invariant (managed role holding AI permission, secret column as AI
input, guardian pipeline lacking deterministic control or a post-AI
deterministic/human gate, assistant pipeline lacking a human draft-approval
checkpoint or post-preview re-scrub step, floor weakening baseline) stops
startup fail-closed.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from governed_metamodel.capabilities import AICapability, CapabilityRole
from governed_metamodel.data import Catalogue
from governed_metamodel.lattice import SensitivityLattice
from governed_metamodel.pipeline import (
    AIStep,
    CheckpointKind,
    DeterministicStep,
    HumanCheckpoint,
    Pipeline,
)
from governed_metamodel.policy import BackendSpec
from governed_metamodel.roles import JurisdictionFloor, RoleCategory, RoleSpec


class SpecError(ValueError):
    """Raised by ``assert_valid_spec`` when one or more M2 invariants fail."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = tuple(problems)
        joined = "\n  - ".join(problems)
        super().__init__(f"invalid AppSpec ({len(problems)} problem(s)):\n  - {joined}")


@dataclass(frozen=True)
class AppSpec:
    """Complete M1 instantiation of the M2 metamodel for an application."""

    name: str
    lattice: SensitivityLattice
    catalogue: Catalogue
    roles: Mapping[str, RoleSpec]
    floor: JurisdictionFloor
    backends: tuple[BackendSpec, ...]
    capabilities: tuple[AICapability, ...]
    pipelines: tuple[Pipeline, ...] = ()
    baseline_floor: JurisdictionFloor | None = None

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("AppSpec requires a non-empty name")
        object.__setattr__(self, "roles", MappingProxyType(dict(self.roles)))
        object.__setattr__(self, "backends", tuple(self.backends))
        object.__setattr__(self, "capabilities", tuple(self.capabilities))
        object.__setattr__(self, "pipelines", tuple(self.pipelines))


def validate_spec(spec: AppSpec) -> list[str]:
    """Return every M2 invariant violation found in ``spec`` (empty list = valid)."""
    problems: list[str] = []

    problems.extend(spec.floor.validate_against_lattice(spec.lattice))
    if spec.baseline_floor is not None and not spec.floor.is_at_least_as_strict_as(
        spec.baseline_floor
    ):
        problems.append(
            f"floor {spec.floor.region_id!r} weakens baseline floor {spec.baseline_floor.region_id!r}"
        )

    for table in spec.catalogue.tables.values():
        if (
            table.default_sensitivity is not None
            and table.default_sensitivity not in spec.lattice.levels
        ):
            problems.append(
                f"table {table.name!r} default_sensitivity {table.default_sensitivity!r} "
                "is not defined in sensitivity lattice"
            )

    owner_roles = [r for r in spec.roles.values() if r.category == RoleCategory.OWNER]
    if not owner_roles:
        problems.append("spec must define at least one OWNER role")
    for key, role in spec.roles.items():
        if key != role.name:
            problems.append(f"role map key {key!r} does not match RoleSpec.name {role.name!r}")

    backend_ids: set[str] = set()
    for backend in spec.backends:
        if backend.id in backend_ids:
            problems.append(f"duplicate backend id: {backend.id!r}")
        backend_ids.add(backend.id)
        if backend.max_sensitivity not in spec.lattice.levels:
            problems.append(
                f"backend {backend.id!r} max_sensitivity {backend.max_sensitivity!r} not in lattice"
            )

    cap_by_id: dict[str, AICapability] = {}
    ai_permissions: set[str] = set()
    for cap in spec.capabilities:
        if cap.id in cap_by_id:
            problems.append(f"duplicate capability id: {cap.id!r}")
        cap_by_id[cap.id] = cap
        ai_permissions.add(cap.permission)

        for ref in cap.inputs:
            if ref.table not in spec.catalogue.tables:
                problems.append(
                    f"capability {cap.id!r} references unknown table {ref.table!r}"
                )
                continue
            table = spec.catalogue.tables[ref.table]
            if ref.column not in table.columns:
                problems.append(
                    f"capability {cap.id!r} references unknown column {ref}"
                )
            elif not table.is_ai_readable(ref.column):
                problems.append(
                    f"capability {cap.id!r} references secret column {ref}"
                )

    for role in spec.roles.values():
        if role.category == RoleCategory.MANAGED:
            forbidden = sorted(role.permissions & ai_permissions)
            if forbidden:
                problems.append(
                    f"MANAGED role {role.name!r} holds AI permission(s): {forbidden}"
                )

    pipeline_ids: set[str] = set()
    for pipeline in spec.pipelines:
        if pipeline.id in pipeline_ids:
            problems.append(f"duplicate pipeline id: {pipeline.id!r}")
        pipeline_ids.add(pipeline.id)

        ai_steps = pipeline.ai_steps()
        for step in ai_steps:
            registered = cap_by_id.get(step.capability.id)
            if registered is None:
                problems.append(
                    f"pipeline {pipeline.id!r} step {step.id!r} uses unregistered capability "
                    f"{step.capability.id!r}"
                )
            elif registered != step.capability:
                problems.append(
                    f"pipeline {pipeline.id!r} step {step.id!r} capability {step.capability.id!r} "
                    "differs from registered specification"
                )

        # Enforce a DeterministicStep re-scrub/re-check between PREVIEW_BEFORE_SEND and any later AIStep.
        for idx, step in enumerate(pipeline.steps):
            if isinstance(step, HumanCheckpoint) and step.kind == CheckpointKind.PREVIEW_BEFORE_SEND:
                if step.prompt_key is None:
                    problems.append(
                        f"pipeline {pipeline.id!r} PREVIEW_BEFORE_SEND checkpoint {step.id!r} "
                        "must declare prompt_key"
                    )
                next_ai_offset = next(
                    (
                        offset
                        for offset, nxt in enumerate(pipeline.steps[idx + 1 :], start=idx + 1)
                        if isinstance(nxt, AIStep)
                    ),
                    None,
                )
                if next_ai_offset is not None and not any(
                    isinstance(mid, DeterministicStep)
                    for mid in pipeline.steps[idx + 1 : next_ai_offset]
                ):
                    problems.append(
                        f"pipeline {pipeline.id!r} must include a DeterministicStep between "
                        f"PREVIEW_BEFORE_SEND checkpoint {step.id!r} and AIStep "
                        f"{pipeline.steps[next_ai_offset].id!r} so human prompt edits are re-scrubbed"
                    )

        roles_in_pipeline = {s.capability.role for s in ai_steps}
        if CapabilityRole.GUARDIAN in roles_in_pipeline:
            if not pipeline.deterministic_steps():
                problems.append(
                    f"guardian pipeline {pipeline.id!r} must include at least one DeterministicStep "
                    "(deterministic checks decide; AI only advises)"
                )
            else:
                last_guardian_idx = max(
                    idx
                    for idx, step in enumerate(pipeline.steps)
                    if isinstance(step, AIStep) and step.capability.role == CapabilityRole.GUARDIAN
                )
                has_post_guard = any(
                    isinstance(step, DeterministicStep)
                    or (
                        isinstance(step, HumanCheckpoint)
                        and step.required
                        and step.kind == CheckpointKind.DRAFT_APPROVAL
                    )
                    for step in pipeline.steps[last_guardian_idx + 1 :]
                )
                if not has_post_guard:
                    problems.append(
                        f"guardian pipeline {pipeline.id!r} must include a DeterministicStep or required "
                        "DRAFT_APPROVAL HumanCheckpoint after its last GUARDIAN AIStep"
                    )
        if CapabilityRole.ASSISTANT in roles_in_pipeline:
            last_assistant_idx = max(
                idx
                for idx, step in enumerate(pipeline.steps)
                if isinstance(step, AIStep) and step.capability.role == CapabilityRole.ASSISTANT
            )
            has_post_approval = any(
                isinstance(step, HumanCheckpoint)
                and step.required
                and step.kind == CheckpointKind.DRAFT_APPROVAL
                for step in pipeline.steps[last_assistant_idx + 1 :]
            )
            if not has_post_approval:
                problems.append(
                    f"assistant pipeline {pipeline.id!r} must include a required DRAFT_APPROVAL "
                    "HumanCheckpoint after its last ASSISTANT AIStep"
                )

    return problems


def assert_valid_spec(spec: AppSpec) -> None:
    """Fail closed if ``validate_spec(spec)`` reports any problem."""
    problems = validate_spec(spec)
    if problems:
        raise SpecError(problems)

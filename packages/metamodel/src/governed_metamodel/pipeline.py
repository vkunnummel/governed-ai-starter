"""Style B Executable DSL Runner: introspectable hybrid pipelines with zero-PII traces.

Applications compose deterministic Python steps (supporting short-circuit ``Veto``),
effect-typed ``AIStep``s (enforced via policy solver, signed envelopes, and
``StrictModel`` validation), and ``HumanCheckpoint``s into immutable ``Pipeline``
definitions executed by ``PipelineRunner``.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType
from typing import Any, Literal, Protocol

from pydantic import ValidationError

from governed_metamodel.capabilities import AICapability, Authority
from governed_metamodel.envelope import SignedEnvelope, assert_backend_allowed, sign_envelope
from governed_metamodel.lattice import SensitivityLattice
from governed_metamodel.policy import (
    BackendSpec,
    ConsentRecord,
    DataContext,
    PolicyNarrower,
    compute_allowed_backends,
    select_backend,
)
from governed_metamodel.roles import JurisdictionFloor, RoleSpec
from governed_metamodel.secret_files import validate_ident


class CheckpointKind(StrEnum):
    """Explicit human-in-the-loop pause points."""

    PREVIEW_BEFORE_SEND = "preview_before_send"
    DRAFT_APPROVAL = "draft_approval"


class StepStatus(StrEnum):
    """Execution outcome of a pipeline step or full pipeline run."""

    OK = "ok"
    VETOED = "vetoed"
    PAUSED = "paused"
    UNAVAILABLE = "unavailable"
    ERROR = "error"


@dataclass(frozen=True)
class Veto:
    """Short-circuit decision returned by a ``DeterministicStep``."""

    code: str
    reason: str
    step_id: str = ""

    def __post_init__(self) -> None:
        validate_ident(self.code, "veto code")


@dataclass(frozen=True)
class DeterministicStep:
    """Pure deterministic Python step; returns state updates or a short-circuit ``Veto``."""

    id: str
    fn: Callable[[Mapping[str, Any]], Mapping[str, Any] | Veto]
    description: str = ""

    def __post_init__(self) -> None:
        validate_ident(self.id, "step id")
        if not callable(self.fn):
            raise TypeError(f"DeterministicStep {self.id!r} fn must be callable")


@dataclass(frozen=True)
class AIStep:
    """Effect-typed probabilistic inference step governed by the M2 policy kernel."""

    id: str
    capability: AICapability
    input_builder: Callable[[Mapping[str, Any]], Mapping[str, Any]]
    output_key: str
    policy_narrower: PolicyNarrower | None = None
    input_keys: tuple[str, ...] | None = None

    def __post_init__(self) -> None:
        validate_ident(self.id, "step id")
        if not callable(self.input_builder):
            raise TypeError(f"AIStep {self.id!r} input_builder must be callable")
        validate_ident(self.output_key, "output_key")
        if self.input_keys is not None:
            object.__setattr__(self, "input_keys", tuple(self.input_keys))
            for key in self.input_keys:
                validate_ident(key, "input_key")


@dataclass(frozen=True)
class HumanCheckpoint:
    """Explicit human preview or draft-approval boundary."""

    id: str
    kind: CheckpointKind
    prompt_key: str | None = None
    required: bool = True

    def __post_init__(self) -> None:
        validate_ident(self.id, "step id")
        if not isinstance(self.kind, CheckpointKind):
            raise TypeError(f"invalid checkpoint kind: {self.kind!r}")
        if self.prompt_key is not None:
            validate_ident(self.prompt_key, "prompt_key")


PipelineStep = DeterministicStep | AIStep | HumanCheckpoint


@dataclass(frozen=True)
class Pipeline:
    """Declarative Style B hybrid workflow over typed steps."""

    id: str
    name: str
    steps: tuple[PipelineStep, ...]

    def __post_init__(self) -> None:
        validate_ident(self.id, "pipeline id")
        if not self.name.strip():
            raise ValueError(f"pipeline {self.id!r} requires a non-empty name")
        steps = tuple(self.steps)
        if not steps:
            raise ValueError(f"pipeline {self.id!r} must contain at least one step")
        seen: set[str] = set()
        for step in steps:
            if step.id in seen:
                raise ValueError(f"pipeline {self.id!r} has duplicate step id: {step.id!r}")
            seen.add(step.id)
        object.__setattr__(self, "steps", steps)

    def ai_steps(self) -> tuple[AIStep, ...]:
        return tuple(s for s in self.steps if isinstance(s, AIStep))

    def deterministic_steps(self) -> tuple[DeterministicStep, ...]:
        return tuple(s for s in self.steps if isinstance(s, DeterministicStep))

    def checkpoints(self) -> tuple[HumanCheckpoint, ...]:
        return tuple(s for s in self.steps if isinstance(s, HumanCheckpoint))

    def capabilities(self) -> tuple[AICapability, ...]:
        return tuple(s.capability for s in self.ai_steps())

    def describe(self) -> list[dict[str, Any]]:
        """Return a zero-PII structural representation of the pipeline for audits/visualization."""
        nodes: list[dict[str, Any]] = []
        for step in self.steps:
            if isinstance(step, DeterministicStep):
                nodes.append({"id": step.id, "kind": "deterministic", "description": step.description})
            elif isinstance(step, AIStep):
                nodes.append({
                    "id": step.id,
                    "kind": "ai",
                    "capability_id": step.capability.id,
                    "role": step.capability.role.value,
                    "authority": step.capability.authority.value,
                    "required_quality": step.capability.required_quality.value,
                })
            else:
                nodes.append({
                    "id": step.id,
                    "kind": "checkpoint",
                    "checkpoint_kind": step.kind.value,
                    "required": step.required,
                })
        return nodes


@dataclass(frozen=True)
class StepTrace:
    """Zero-PII audit record for a single executed pipeline step."""

    step_id: str
    step_kind: Literal["deterministic", "ai", "checkpoint"]
    status: StepStatus
    authority: Authority | None = None
    backend_id: str | None = None
    effective_sensitivity: str | None = None
    duration_ms: float = 0.0
    code: str | None = None


@dataclass(frozen=True)
class ExecutionTrace:
    """Zero-PII audit trail for an entire pipeline execution."""

    pipeline_id: str
    status: StepStatus
    steps: tuple[StepTrace, ...]
    backends_used: tuple[str, ...]


@dataclass(frozen=True)
class PipelineResult:
    """Outcome of running a Style B ``Pipeline``."""

    status: StepStatus
    state: Mapping[str, Any]
    trace: ExecutionTrace
    veto: Veto | None = None
    paused_at: str | None = None


ExecutorResult = Mapping[str, Any] | tuple[str, Mapping[str, Any]]


class AIExecutor(Protocol):
    """Transport/runtime interface called by ``PipelineRunner`` with a signed envelope.

    May return either ``raw_output`` (defaulting chosen backend to ``backend.id``)
    or ``(chosen_backend_id, raw_output)`` when delegating over HTTP to a runtime
    that selects among ``envelope.allowed_backends``.
    """

    def execute(self, envelope: SignedEnvelope, backend: BackendSpec) -> ExecutorResult: ...


class PolicyRuntimeSpec(Protocol):
    """Minimal structural interface required by ``PipelineRunner`` (satisfied by ``AppSpec``)."""

    @property
    def lattice(self) -> SensitivityLattice: ...

    @property
    def floor(self) -> JurisdictionFloor: ...

    @property
    def roles(self) -> Mapping[str, RoleSpec]: ...

    @property
    def backends(self) -> tuple[BackendSpec, ...]: ...


CheckpointHandler = Callable[[HumanCheckpoint, Mapping[str, Any]], Mapping[str, Any] | None]


def _compose_narrowers(
    first: PolicyNarrower | None,
    second: PolicyNarrower | None,
) -> PolicyNarrower | None:
    if first is None:
        return second
    if second is None:
        return first

    def _combined(cap: AICapability, ctx: DataContext, allowed: frozenset[str]) -> frozenset[str]:
        step_set = frozenset(first(cap, ctx, allowed)) & allowed
        return frozenset(second(cap, ctx, step_set)) & step_set

    return _combined


class PipelineRunner:
    """Executes Style B pipelines under M2 policy, signing, validation, and tracing guarantees."""

    def __init__(
        self,
        spec: PolicyRuntimeSpec,
        executor: AIExecutor,
        signing_secret: bytes | str,
        *,
        available_backends: frozenset[str] | None = None,
        envelope_ttl_seconds: int = 60,
    ) -> None:
        self._spec = spec
        self._executor = executor
        self._signing_secret = signing_secret
        self._available_backends = available_backends
        self._envelope_ttl_seconds = envelope_ttl_seconds

    def run(
        self,
        pipeline: Pipeline,
        initial_state: Mapping[str, Any],
        context: DataContext,
        consents: Sequence[ConsentRecord] | Mapping[str, ConsentRecord],
        *,
        checkpoint_handler: CheckpointHandler | None = None,
        policy_narrower: PolicyNarrower | None = None,
        now: int | None = None,
    ) -> PipelineResult:
        state: dict[str, Any] = dict(initial_state)
        traces: list[StepTrace] = []
        backends_used: list[str] = []

        def finish(
            status: StepStatus,
            *,
            veto: Veto | None = None,
            paused_at: str | None = None,
        ) -> PipelineResult:
            return PipelineResult(
                status=status,
                state=MappingProxyType(dict(state)),
                trace=ExecutionTrace(
                    pipeline_id=pipeline.id,
                    status=status,
                    steps=tuple(traces),
                    backends_used=tuple(backends_used),
                ),
                veto=veto,
                paused_at=paused_at,
            )

        for step in pipeline.steps:
            t0 = time.monotonic()

            if isinstance(step, DeterministicStep):
                outcome = step.fn(MappingProxyType(state))
                elapsed = round((time.monotonic() - t0) * 1000.0, 3)
                if isinstance(outcome, Veto):
                    veto = Veto(code=outcome.code, reason=outcome.reason, step_id=step.id)
                    traces.append(StepTrace(
                        step_id=step.id,
                        step_kind="deterministic",
                        status=StepStatus.VETOED,
                        authority=Authority.DETERMINISTIC,
                        duration_ms=elapsed,
                        code=veto.code,
                    ))
                    return finish(StepStatus.VETOED, veto=veto)
                state.update(outcome)
                traces.append(StepTrace(
                    step_id=step.id,
                    step_kind="deterministic",
                    status=StepStatus.OK,
                    authority=Authority.DETERMINISTIC,
                    duration_ms=elapsed,
                ))
                continue

            if isinstance(step, HumanCheckpoint):
                updates = checkpoint_handler(step, MappingProxyType(state)) if checkpoint_handler else None
                elapsed = round((time.monotonic() - t0) * 1000.0, 3)
                if updates is None and step.required:
                    traces.append(StepTrace(
                        step_id=step.id,
                        step_kind="checkpoint",
                        status=StepStatus.PAUSED,
                        duration_ms=elapsed,
                        code=step.kind.value,
                    ))
                    return finish(StepStatus.PAUSED, paused_at=step.id)
                if updates:
                    if step.kind == CheckpointKind.PREVIEW_BEFORE_SEND and (
                        step.prompt_key is None or set(updates.keys()) - {step.prompt_key}
                    ):
                        raise ValueError(
                            f"checkpoint {step.id!r} override may only update prompt_key {step.prompt_key!r}"
                        )
                    state.update(updates)
                traces.append(StepTrace(
                    step_id=step.id,
                    step_kind="checkpoint",
                    status=StepStatus.OK,
                    duration_ms=elapsed,
                    code=step.kind.value,
                ))
                continue

            combined_narrower = _compose_narrowers(step.policy_narrower, policy_narrower)
            decision = compute_allowed_backends(
                lattice=self._spec.lattice,
                floor=self._spec.floor,
                roles=self._spec.roles,
                backends=self._spec.backends,
                capability=step.capability,
                context=context,
                consents=consents,
                policy_narrower=combined_narrower,
            )
            backend = select_backend(
                self._spec.backends,
                decision.allowed_backends,
                step.capability.required_quality,
                available_ids=self._available_backends,
            )
            if backend is None:
                elapsed = round((time.monotonic() - t0) * 1000.0, 3)
                traces.append(StepTrace(
                    step_id=step.id,
                    step_kind="ai",
                    status=StepStatus.UNAVAILABLE,
                    authority=step.capability.authority,
                    effective_sensitivity=decision.effective_sensitivity,
                    duration_ms=elapsed,
                    code="assistant_unavailable",
                ))
                return finish(StepStatus.UNAVAILABLE)

            inputs = state if step.input_keys is None else {key: state[key] for key in step.input_keys}
            payload = dict(step.input_builder(MappingProxyType(inputs)))
            signed_allowed = (
                decision.allowed_backends & self._available_backends
                if self._available_backends is not None
                else decision.allowed_backends
            )
            envelope = sign_envelope(
                capability_id=step.capability.id,
                capability_role=step.capability.role,
                authority=step.capability.authority,
                required_quality=step.capability.required_quality,
                effective_sensitivity=decision.effective_sensitivity,
                allowed_backends=(backend.id,) if backend.destination_id else signed_allowed,
                destination_id=backend.destination_id,
                payload=payload,
                secret=self._signing_secret,
                now=now,
                ttl_seconds=self._envelope_ttl_seconds,
            )
            assert_backend_allowed(envelope, backend.id)

            exec_result = self._executor.execute(envelope, backend)
            if isinstance(exec_result, tuple) and len(exec_result) == 2:
                chosen_id, raw_output = str(exec_result[0]), exec_result[1]
            else:
                chosen_id, raw_output = backend.id, exec_result  # type: ignore[assignment]
            assert_backend_allowed(envelope, chosen_id)

            try:
                validated = step.capability.output_schema.model_validate(raw_output)
            except ValidationError:
                elapsed = round((time.monotonic() - t0) * 1000.0, 3)
                traces.append(StepTrace(
                    step_id=step.id,
                    step_kind="ai",
                    status=StepStatus.ERROR,
                    authority=step.capability.authority,
                    backend_id=chosen_id,
                    effective_sensitivity=decision.effective_sensitivity,
                    duration_ms=elapsed,
                    code="invalid_ai_output",
                ))
                return finish(StepStatus.ERROR)

            elapsed = round((time.monotonic() - t0) * 1000.0, 3)
            state[step.output_key] = validated
            backends_used.append(chosen_id)
            traces.append(StepTrace(
                step_id=step.id,
                step_kind="ai",
                status=StepStatus.OK,
                authority=step.capability.authority,
                backend_id=chosen_id,
                effective_sensitivity=decision.effective_sensitivity,
                duration_ms=elapsed,
            ))

        return finish(StepStatus.OK)

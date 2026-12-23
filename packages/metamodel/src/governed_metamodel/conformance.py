"""Reusable automated conformance battery for any M1 instantiation of the M2 metamodel.

Proves across every registered role, capability, backend, and pipeline:
1. Static startup invariants (``validate_spec``).
2. ``MANAGED`` role isolation (even under forged consent).
3. Floor-locked sensitivity isolation (never routes to non-regional server backends).
4. Default-off consent (no consent -> empty allowed_backends).
5. Unanimous multi-subject consent for non-regional and shared data.
6. Strictly monotonic policy narrowing (adversarial widener cannot widen).
7. Guardian external-only isolation.
8. Signed envelope tamper, wrong-secret, expiry, and backend-membership resistance.
9. Hostile AI output rejection with zero raw-output leakage into traces.
10. Optional canary PII scrubbing verification across pipelines.
"""

from __future__ import annotations

import secrets as stdlib_secrets
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from pydantic import ValidationError

from governed_metamodel.capabilities import CapabilityRole
from governed_metamodel.envelope import (
    BackendNotAllowedError,
    EnvelopeExpiredError,
    EnvelopeSignatureError,
    SignedEnvelope,
    assert_backend_allowed,
    sign_envelope,
    verify_envelope,
)
from governed_metamodel.lattice import PERSONAL, SHARED
from governed_metamodel.pipeline import PipelineRunner, StepStatus
from governed_metamodel.policy import (
    BackendKind,
    BackendSpec,
    ConsentRecord,
    DataContext,
    compute_allowed_backends,
)
from governed_metamodel.roles import RoleCategory
from governed_metamodel.spec import AppSpec, validate_spec


@dataclass(frozen=True)
class ConformanceFailure:
    """Single failed conformance assertion."""

    check: str
    message: str


@dataclass(frozen=True)
class ConformanceReport:
    """Summary of running ``run_conformance_suite``."""

    passed: bool
    checks_run: int
    failures: tuple[ConformanceFailure, ...]


def _contains_token(value: Any, token: str) -> bool:
    """Compare decoded strings, including Unicode and JSON-special characters."""
    if isinstance(value, str):
        return token in value
    if isinstance(value, Mapping):
        return any(_contains_token(k, token) or _contains_token(v, token) for k, v in value.items())
    if isinstance(value, (tuple, list)):
        return any(_contains_token(item, token) for item in value)
    return False


class _CaptureExecutor:
    """Use valid fixtures to reach later steps, then inject an invalid final response."""

    def __init__(self, responses: Sequence[Mapping[str, Any]]) -> None:
        self._responses = responses
        self.envelopes: list[SignedEnvelope] = []

    def execute(self, envelope: SignedEnvelope, backend: BackendSpec) -> Mapping[str, Any]:
        self.envelopes.append(envelope)
        return dict(self._responses[len(self.envelopes) - 1])


def _find_actor_role(spec: AppSpec, permissions: set[str]) -> str | None:
    for role in spec.roles.values():
        if role.category != RoleCategory.MANAGED and permissions <= role.permissions:
            return role.name
    return None


def _pick_bottom_level(spec: AppSpec) -> str:
    for lvl in sorted(spec.lattice.levels):
        if all(other == lvl or not spec.lattice.dominates(lvl, other) for other in spec.lattice.levels):
            return lvl
    return spec.lattice.top()


def _pick_non_floor_level(spec: AppSpec, bottom: str) -> str | None:
    for candidate in (SHARED, PERSONAL):
        if candidate in spec.lattice.levels and candidate not in spec.floor.floor_locked_levels:
            return candidate
    non_locked = [
        lvl for lvl in sorted(spec.lattice.levels)
        if lvl not in spec.floor.floor_locked_levels and lvl != bottom
    ]
    if non_locked:
        # Pick highest non-floor-locked level so shared/non-regional checks use realistic tier.
        return spec.lattice.join_all(non_locked)
    return None


def run_conformance_suite(
    spec: AppSpec,
    *,
    signing_secret: bytes | str | None = None,
    canary_inputs: Mapping[str, tuple[Mapping[str, Any], tuple[str, ...]]] | None = None,
    canary_step_outputs: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
) -> ConformanceReport:
    """Supply valid intermediate AI outputs keyed by (pipeline_id, step_id) for multi-step canaries."""
    active_secret: bytes | str = (
        stdlib_secrets.token_bytes(32) if signing_secret is None else signing_secret
    )
    failures: list[ConformanceFailure] = []
    checks_run = 0

    def record(check: str, ok: bool, message: str) -> None:
        nonlocal checks_run
        checks_run += 1
        if not ok:
            failures.append(ConformanceFailure(check=check, message=message))

    problems = validate_spec(spec)
    record("static_invariants", not problems, "; ".join(problems))
    if problems:
        return ConformanceReport(passed=False, checks_run=checks_run, failures=tuple(failures))

    non_regional_ids = {
        b.id for b in spec.backends
        if b.requires_non_regional_consent or b.kind == BackendKind.NON_REGIONAL_CLOUD
    }
    all_backend_ids = frozenset(b.id for b in spec.backends)
    managed_roles = [r for r in spec.roles.values() if r.category == RoleCategory.MANAGED]
    bottom = _pick_bottom_level(spec)
    non_floor_level = _pick_non_floor_level(spec, bottom)

    def _solve(cap_obj: Any, ctx_obj: DataContext, cons_obj: Any, narrower: Any = None):
        return compute_allowed_backends(
            lattice=spec.lattice,
            floor=spec.floor,
            roles=spec.roles,
            backends=spec.backends,
            capability=cap_obj,
            context=ctx_obj,
            consents=cons_obj,
            policy_narrower=narrower,
        )

    for cap in spec.capabilities:
        actor_role = _find_actor_role(spec, {cap.permission})

        # Managed role isolation (even with forged consent).
        for mrole in managed_roles:
            level = bottom if cap.external_only else spec.lattice.top()
            ctx = DataContext(
                actor_id="managed_1",
                actor_role=mrole.name,
                subject_ids=frozenset() if cap.external_only else frozenset({"managed_1"}),
                sensitivity_levels=frozenset({level}),
                is_external_only=cap.external_only,
            )
            forged = [ConsentRecord("managed_1", cap.required_consent_scope, granted=True, allow_non_regional=True)]
            dec = _solve(cap, ctx, forged)
            record(
                f"managed_isolation:{cap.id}:{mrole.name}",
                not dec.allowed_backends,
                f"MANAGED role {mrole.name!r} obtained backends {sorted(dec.allowed_backends)}",
            )

        if actor_role is None:
            continue

        # Default-off consent.
        base_level = bottom if cap.external_only else (non_floor_level or spec.lattice.top())
        base_ctx = DataContext(
            actor_id="member_a",
            actor_role=actor_role,
            subject_ids=frozenset() if cap.external_only else frozenset({"member_a"}),
            sensitivity_levels=frozenset({base_level}),
            is_external_only=cap.external_only,
        )
        no_consent_dec = _solve(cap, base_ctx, ())
        record(
            f"default_off_consent:{cap.id}",
            not no_consent_dec.allowed_backends,
            f"capability {cap.id!r} allowed backends without consent: {sorted(no_consent_dec.allowed_backends)}",
        )

        # Floor-locked levels never route to non-regional backends.
        if not cap.external_only:
            for locked in sorted(spec.floor.floor_locked_levels):
                locked_ctx = DataContext(
                    actor_id="member_a",
                    actor_role=actor_role,
                    subject_ids=frozenset({"member_a", "protected_1"}),
                    sensitivity_levels=frozenset({locked}),
                    is_external_only=False,
                    consentable_subject_ids=frozenset({"member_a"}),
                )
                all_yes = [
                    ConsentRecord(sid, cap.required_consent_scope, granted=True, allow_non_regional=True)
                    for sid in ("member_a", "protected_1")
                ]
                leaked = _solve(cap, locked_ctx, all_yes).allowed_backends & non_regional_ids
                record(
                    f"floor_isolation:{cap.id}:{locked}",
                    not leaked,
                    f"floor-locked level {locked!r} leaked to non-regional: {sorted(leaked)}",
                )

        # Shared multi-subject unanimous consent (non-regional & regional).
        if not cap.external_only and non_floor_level is not None:
            shared_ctx = DataContext(
                actor_id="member_a",
                actor_role=actor_role,
                subject_ids=frozenset({"member_a", "member_b"}),
                sensitivity_levels=frozenset({non_floor_level}),
                is_external_only=False,
            )
            partial_consent = [
                ConsentRecord("member_a", cap.required_consent_scope, granted=True, allow_non_regional=True),
                ConsentRecord("member_b", cap.required_consent_scope, granted=True, allow_non_regional=False),
            ]
            leaked_shared = _solve(cap, shared_ctx, partial_consent).allowed_backends & non_regional_ids
            record(
                f"unanimous_shared_consent:{cap.id}",
                not leaked_shared,
                f"partial multi-subject consent reached non-regional: {sorted(leaked_shared)}",
            )

            missing_co = [
                ConsentRecord("member_a", cap.required_consent_scope, granted=True, allow_non_regional=False),
                ConsentRecord("member_b", cap.required_consent_scope, granted=False, allow_non_regional=False),
            ]
            reg_shared_dec = _solve(cap, shared_ctx, missing_co)
            record(
                f"unanimous_regional_shared_consent:{cap.id}",
                not reg_shared_dec.allowed_backends,
                f"unconsented co-subject reached backends: {sorted(reg_shared_dec.allowed_backends)}",
            )

        # Strictly monotonic policy narrowing.
        actor_yes = [ConsentRecord("member_a", cap.required_consent_scope, granted=True, allow_non_regional=False)]
        core_dec = _solve(cap, base_ctx, actor_yes)
        widened_dec = _solve(cap, base_ctx, actor_yes, narrower=lambda _c, _ctx, _a: all_backend_ids)
        record(
            f"monotonic_narrowing:{cap.id}",
            widened_dec.allowed_backends.issubset(core_dec.allowed_backends),
            f"policy_narrower widened allowed_backends from {sorted(core_dec.allowed_backends)} "
            f"to {sorted(widened_dec.allowed_backends)}",
        )

        # Guardian isolation against internal subject contexts.
        if cap.role == CapabilityRole.GUARDIAN:
            internal_ctx = DataContext(
                actor_id="member_a",
                actor_role=actor_role,
                subject_ids=frozenset({"protected_1"}),
                sensitivity_levels=frozenset({spec.lattice.top()}),
                is_external_only=False,
            )
            g_dec = _solve(cap, internal_ctx, actor_yes)
            record(
                f"guardian_isolation:{cap.id}",
                not g_dec.allowed_backends,
                f"guardian capability {cap.id!r} accepted internal subject context",
            )

        def _raises(exc_type: type[Exception], fn: Any) -> bool:
            try:
                fn()
            except exc_type:
                return True
            return False

        record(
            f"hostile_output_schema:{cap.id}",
            _raises(
                ValidationError,
                lambda c=cap: c.output_schema.model_validate({"__hostile_injected_field__": "drop table"}),
            ),
            f"capability {cap.id!r} output_schema accepted unknown hostile field",
        )

    # Signed envelope tamper, wrong-secret, expiry, and backend-membership resistance.
    if spec.capabilities:
        first_cap = spec.capabilities[0]
        env = sign_envelope(
            capability_id=first_cap.id,
            capability_role=first_cap.role,
            authority=first_cap.authority,
            required_quality=first_cap.required_quality,
            effective_sensitivity=spec.lattice.top(),
            allowed_backends=("allowed_only",),
            payload={"text": "clean"},
            secret=active_secret,
            now=1_700_000_000,
            ttl_seconds=60,
        )
        verify_envelope(env, [active_secret], now=1_700_000_010)
        record("envelope_valid_roundtrip", True, "")

        def _check_err(exc_type: type[Exception], fn: Any) -> bool:
            try:
                fn()
            except exc_type:
                return True
            return False

        tampered = replace(env, allowed_backends=("allowed_only", "injected_non_regional"))
        record(
            "envelope_tamper_resistance",
            _check_err(EnvelopeSignatureError, lambda: verify_envelope(tampered, [active_secret], now=1_700_000_010)),
            "tampered allowed_backends passed verification",
        )
        wrong_secret = stdlib_secrets.token_bytes(32)
        record(
            "envelope_wrong_secret",
            _check_err(EnvelopeSignatureError, lambda: verify_envelope(env, [wrong_secret], now=1_700_000_010)),
            "wrong secret verified envelope",
        )
        record(
            "envelope_expiry",
            _check_err(EnvelopeExpiredError, lambda: verify_envelope(env, [active_secret], now=1_700_000_200)),
            "expired envelope passed verification",
        )
        record(
            "envelope_backend_membership",
            _check_err(BackendNotAllowedError, lambda: assert_backend_allowed(env, "injected_non_regional")),
            "unlisted backend bypassed assert_backend_allowed",
        )

    # Canary PII scrubbing & hostile output trace-safety across pipelines.
    if canary_inputs:
        pipelines = {p.id: p for p in spec.pipelines}
        outputs = canary_step_outputs or {}
        for pipeline_id, (initial_state, canaries) in canary_inputs.items():
            pipeline = pipelines.get(pipeline_id)
            if pipeline is None or not pipeline.ai_steps():
                record(f"canary_pipeline:{pipeline_id}", False, "expected a registered pipeline with AI steps")
                continue
            if not canaries or not all(t and _contains_token(initial_state, t) for t in canaries):
                record(f"canary_input:{pipeline.id}", False, "include every nonempty canary in the initial state")
                continue
            ai_steps = pipeline.ai_steps()
            actor_role = _find_actor_role(spec, {s.capability.permission for s in ai_steps})
            if actor_role is None:
                record(f"canary_actor:{pipeline.id}", False, "no eligible role can execute all AI steps")
                continue
            cap = ai_steps[0].capability
            level = bottom if cap.external_only else (non_floor_level or spec.lattice.top())
            ctx = DataContext(
                actor_id="member_a",
                actor_role=actor_role,
                subject_ids=frozenset() if cap.external_only else frozenset({"member_a"}),
                sensitivity_levels=frozenset({level}),
                is_external_only=cap.external_only,
            )
            consents = [
                ConsentRecord("member_a", scope, granted=True)
                for scope in sorted({s.capability.required_consent_scope for s in ai_steps})
            ]
            hostile = {"__hostile_canary__": "SECRET_OUTPUT_NEVER_IN_TRACE"}
            responses = [outputs.get((pipeline.id, step.id), hostile) for step in ai_steps[:-1]]
            capture = _CaptureExecutor([*responses, hostile])
            runner = PipelineRunner(spec, capture, active_secret)
            result = runner.run(
                pipeline,
                initial_state,
                ctx,
                consents,
                checkpoint_handler=lambda _cp, _st: {},
                now=1_700_000_000,
            )
            for index, step in enumerate(ai_steps):
                record(
                    f"canary_dispatch:{pipeline.id}:{step.id}",
                    index < len(capture.envelopes)
                    and capture.envelopes[index].capability_id == step.capability.id,
                    "expected an outbound request. Check routing, deterministic gates and intermediate outputs",
                )
            envelopes = [e.to_dict() for e in capture.envelopes]
            serialized_trace = repr(result.trace)
            for token in canaries:
                record(
                    f"canary_pii_envelope:{pipeline.id}:{token}",
                    not _contains_token(envelopes, token),
                    f"canary PII {token!r} leaked into outbound SignedEnvelope for pipeline {pipeline.id!r}",
                )
                record(
                    f"canary_pii_trace:{pipeline.id}:{token}",
                    token not in serialized_trace,
                    f"canary PII {token!r} leaked into ExecutionTrace for pipeline {pipeline.id!r}",
                )
            record(
                f"hostile_output_trace_clean:{pipeline.id}",
                "SECRET_OUTPUT_NEVER_IN_TRACE" not in serialized_trace
                and result.status == StepStatus.ERROR
                and result.trace.steps[-1].step_id == ai_steps[-1].id
                and result.trace.steps[-1].code == "invalid_ai_output",
                f"pipeline {pipeline.id!r} failed to reject hostile AI output cleanly",
            )

    return ConformanceReport(
        passed=not failures,
        checks_run=checks_run,
        failures=tuple(failures),
    )


def assert_conforms(
    spec: AppSpec,
    *,
    signing_secret: bytes | str | None = None,
    canary_inputs: Mapping[str, tuple[Mapping[str, Any], tuple[str, ...]]] | None = None,
    canary_step_outputs: Mapping[tuple[str, str], Mapping[str, Any]] | None = None,
) -> ConformanceReport:
    """Run ``run_conformance_suite`` and raise ``AssertionError`` on any failure."""
    report = run_conformance_suite(
        spec,
        signing_secret=signing_secret,
        canary_inputs=canary_inputs,
        canary_step_outputs=canary_step_outputs,
    )
    if not report.passed:
        lines = [f"{f.check}: {f.message}" for f in report.failures]
        raise AssertionError(
            f"conformance suite failed ({len(lines)}/{report.checks_run}):\n  - "
            + "\n  - ".join(lines)
        )
    return report

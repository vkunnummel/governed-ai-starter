"""Core AI orchestration seam: preview (zero outbound calls), execute (HMAC envelope), and HTTP transport."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from governed_metamodel.envelope import SignedEnvelope, assert_backend_allowed
from governed_metamodel.pipeline import (
    CheckpointKind,
    HumanCheckpoint,
    Pipeline,
    PipelineResult,
    PipelineRunner,
    StepStatus,
)
from governed_metamodel.policy import (
    BackendKind,
    BackendSpec,
    PolicyDecision,
    PolicyNarrower,
    compute_allowed_backends,
)

from governed_core import limits, regions, registry, roles, rules, web
from governed_core.ai import consents as ai_consents
from governed_core.ai import readiness
from governed_core.ai.destinations import destinations
from governed_core.ai.resolver import EntityRef, resolve_data_context

AI_TIMEOUT_SECONDS = 25.0
MAX_AI_RESPONSE_BYTES = 65_536

_client_lock = threading.Lock()
_shared_http_client: Any = None


def _get_shared_http_client() -> Any:
    global _shared_http_client
    with _client_lock:
        if _shared_http_client is None:
            import httpx

            _shared_http_client = httpx.Client(
                timeout=AI_TIMEOUT_SECONDS,
                trust_env=False,
                follow_redirects=False,
            )
        return _shared_http_client


def close_http_client() -> None:
    """Close the shared httpx.Client on application shutdown."""
    global _shared_http_client
    with _client_lock:
        if _shared_http_client is not None:
            _shared_http_client.close()
            _shared_http_client = None


class _PreviewForbiddenExecutor:
    """Guard executor guaranteeing preview can never trigger outbound AI calls."""

    def execute(self, envelope: SignedEnvelope, backend: BackendSpec) -> Mapping[str, Any]:
        raise RuntimeError("AI execution attempted during preview")


@dataclass(frozen=True)
class PreviewOutcome:
    preview_text: str
    allowed_backends: tuple[str, ...]
    effective_sensitivity: str
    configured: bool
    destinations: tuple[BackendSpec, ...]
    routing_warning: str | None


@dataclass(frozen=True)
class ExecuteOutcome:
    backend_id: str
    effective_sensitivity: str
    draft: Any = None
    result: PipelineResult | None = None


def service_url() -> str:
    return os.environ.get("AI_SERVICE_URL", "").strip().rstrip("/")


def _signing_secret() -> str:
    return os.environ.get("AI_SHARED_SECRET", "").strip()


def configured() -> bool:
    """Return True iff AI_SERVICE_URL and a valid AI_SHARED_SECRET (>=16 bytes) are configured."""
    return bool(service_url()) and len(_signing_secret().encode("utf-8")) >= 16


def default_backends(
    active_region: regions.Region | None = None,
    ed: registry.Edition | None = None,
) -> tuple[BackendSpec, ...]:
    """Build the server-proxied AI backend tiers for the active region and edition."""
    reg = active_region or regions.active()
    if ed is not None and ed.backends is not None:
        return ed.backends(reg, ed)

    lvls = ed.lattice_levels if ed is not None else registry.LatticeLevels()
    floor = reg.to_jurisdiction_floor(ed.lattice if ed is not None else None)
    specs = []
    for route in destinations(os.environ, floor.region_id):
        if route.kind == BackendKind.LOCAL_SERVER and os.getenv("AI_LOCAL_SERVER_ENABLED") != "1":
            continue
        if route.kind == BackendKind.NON_REGIONAL_CLOUD and os.getenv("AI_NON_REGIONAL_ENABLED") != "1":
            continue
        maximum = lvls.shared if route.kind == BackendKind.NON_REGIONAL_CLOUD else lvls.restricted
        specs.append(route.spec(maximum, available=bool(route.url)))
    return tuple(specs)


class HttpAIExecutor:
    """HTTP transport sending canonical HMAC SignedEnvelopes to the stateless AI runtime."""

    def __init__(
        self, service_url: str, *, http_client: Any | None = None,
        before_dispatch: Callable[[SignedEnvelope, BackendSpec], None] | None = None,
    ) -> None:
        self._before_dispatch = before_dispatch
        self._url = service_url.rstrip("/")
        self._client = http_client

    def _get_client(self) -> Any:
        return self._client if self._client is not None else _get_shared_http_client()

    def execute(self, envelope: SignedEnvelope, backend: BackendSpec) -> tuple[str, Mapping[str, Any]]:
        if self._before_dispatch is not None:
            self._before_dispatch(envelope, backend)
        client = self._get_client()
        try:
            with client.stream(
                "POST",
                f"{self._url}/v1/execute",
                json=envelope.to_dict(),
                headers={
                    "Content-Type": "application/json",
                    "Accept": "application/json",
                    "Accept-Encoding": "identity",
                },
            ) as resp:
                if resp.status_code == 503:
                    raise web.ApiError(503, "assistant_unavailable", "AI service is currently unavailable")
                if resp.status_code != 200:
                    raise web.ApiError(502, "upstream_error", "AI runtime rejected the request")
                declared = resp.headers.get("content-length")
                if declared is not None and (not declared.isdigit() or int(declared) > MAX_AI_RESPONSE_BYTES):
                    raise web.ApiError(502, "upstream_error", "AI runtime response too large")
                buf = bytearray()
                for chunk in resp.iter_bytes():
                    buf += chunk
                    if len(buf) > MAX_AI_RESPONSE_BYTES:
                        raise web.ApiError(502, "upstream_error", "AI runtime response too large")
                body = json.loads(bytes(buf).decode("utf-8"))
        except web.ApiError:
            raise
        except Exception:
            raise web.ApiError(503, "assistant_unavailable", "Could not reach AI runtime") from None

        chosen_id = str(body.get("backend_id") or "")
        assert_backend_allowed(envelope, chosen_id)
        output = body.get("output")
        if not isinstance(output, dict):
            raise web.ApiError(502, "invalid_ai_output", "AI runtime returned malformed output")
        return chosen_id, output


def _require_registered_pipeline(pipeline: Pipeline) -> tuple[Any, ...]:
    if pipeline not in registry.edition().ai_pipelines:
        raise RuntimeError(f"Pipeline {pipeline.id!r} is not registered in the active edition")
    ai_steps = pipeline.ai_steps()
    if not ai_steps:
        raise RuntimeError(f"Pipeline {pipeline.id!r} declares no AIStep")
    return ai_steps


def _check_pipeline_permissions(me: Mapping[str, Any], ai_steps: Sequence[Any]) -> None:
    for step in ai_steps:
        perm = step.capability.permission
        if not roles.can(me, perm):
            raise web.ApiError(403, "not_allowed", f"Permission {perm!r} is required")


def _require_allowed(decision: PolicyDecision) -> None:
    if decision.allowed_backends:
        return
    reasons = decision.reasons.values()
    if "actor_consent_missing" in reasons:
        raise web.ApiError(403, "ai_consent_required", "Enable your personal AI consent first")
    if "subject_consent_missing" in reasons:
        raise web.ApiError(
            403, "ai_not_allowed", "AI requires consent from all participants who can grant it.",
            audit_reason="subject_consent_missing",
        )
    raise web.ApiError(403, "ai_not_allowed", "No allowed AI backend satisfies policy for this request")


def check_member_attempt(me: dict[str, Any], stage: Literal["preview", "execute"]) -> None:
    """Commit the attempt before authorization so a denial cannot roll back its counter."""
    if stage == "preview":
        wait = limits.hit_rate("ai_preview", str(me["id"]), rules.AI_PREVIEWS_PER_MINUTE, 60)
    else:
        wait = limits.hit_rate("ai_exec_member", str(me["id"]), rules.AI_REQUESTS_PER_HOUR, 3600)
    if wait:
        raise web.too_many_tries(wait)


def run_preview(
    pipeline: Pipeline,
    initial_state: Mapping[str, Any],
    me: dict[str, Any],
    *,
    entities: Sequence[EntityRef] = (),
    external_only: bool = False,
    policy_narrower: PolicyNarrower | None = None,
    conn: Any = None,
    member_rate_checked: bool = False,
) -> PreviewOutcome:
    """Run deterministic pre-steps and policy solver up to PREVIEW_BEFORE_SEND (zero AI calls)."""
    if roles.is_managed(me):
        raise web.ApiError(403, "managed_role_forbidden", "Managed accounts cannot use AI")
    ai_steps = _require_registered_pipeline(pipeline)
    _check_pipeline_permissions(me, ai_steps)
    if not member_rate_checked:
        check_member_attempt(me, "preview")

    ed = registry.edition()
    context = resolve_data_context(me, entities=entities, external_only=external_only, conn=conn)
    backends = default_backends(ed=ed)
    spec = registry.to_metamodel_spec(ed, backends=backends)
    scopes = {step.capability.required_consent_scope for step in ai_steps}
    subjects = context.subject_ids | {context.actor_id}
    consent_recs = ai_consents.load_consents_for_scopes(me["group_id"], subjects, scopes, conn=conn)

    decision = compute_allowed_backends(
        lattice=spec.lattice,
        floor=spec.floor,
        roles=spec.roles,
        backends=spec.backends,
        capability=ai_steps[0].capability,
        context=context,
        consents=consent_recs,
        policy_narrower=policy_narrower,
    )
    _require_allowed(decision)

    ready, warning = readiness.eligible(spec.backends, decision.allowed_backends, ai_steps[0].capability.required_quality)

    def outcome(text: str) -> PreviewOutcome:
        return PreviewOutcome(
            preview_text=text,
            allowed_backends=tuple(sorted(b.id for b in ready)),
            effective_sensitivity=decision.effective_sensitivity,
            configured=configured(),
            destinations=ready,
            routing_warning=warning,
        )

    if not any(
        isinstance(s, HumanCheckpoint) and s.kind == CheckpointKind.PREVIEW_BEFORE_SEND
        for s in pipeline.steps
    ):
        return outcome("")

    runner = PipelineRunner(spec, _PreviewForbiddenExecutor(), "preview-placeholder-secret-123456")
    preview_key: str | None = None

    def _stop_at_preview(cp: HumanCheckpoint, _st: Mapping[str, Any]):
        nonlocal preview_key
        if cp.kind == CheckpointKind.PREVIEW_BEFORE_SEND:
            preview_key = cp.prompt_key
            return None
        return {}

    result = runner.run(
        pipeline,
        initial_state,
        context,
        consent_recs,
        checkpoint_handler=_stop_at_preview,
        policy_narrower=policy_narrower,
    )
    if result.status == StepStatus.VETOED and result.veto:
        raise web.ApiError(422, result.veto.code, result.veto.reason)
    text = str(result.state.get(preview_key, "")) if preview_key else ""
    return outcome(text)


def run_execute(
    pipeline: Pipeline,
    initial_state: Mapping[str, Any],
    me: dict[str, Any],
    *,
    entities: Sequence[EntityRef] = (),
    external_only: bool = False,
    prompt_override: str | None = None,
    preferred_backend_id: str | None = None,
    policy_narrower: PolicyNarrower | None = None,
    executor: Any | None = None,
    before_dispatch: Callable[[SignedEnvelope, BackendSpec], None] | None = None,
    conn: Any = None,
    member_rate_checked: bool = False,
) -> ExecuteOutcome:
    """Run the governed server-proxied AI pipeline up to DRAFT_APPROVAL / completion without saving the draft."""
    if roles.is_managed(me):
        raise web.ApiError(403, "managed_role_forbidden", "Managed accounts cannot use AI")
    ai_steps = _require_registered_pipeline(pipeline)
    _check_pipeline_permissions(me, ai_steps)

    if executor is not None and before_dispatch is not None:
        raise ValueError("A dispatch guard requires the built-in HTTP executor")
    if executor is None and not configured():
        raise web.ApiError(503, "assistant_unavailable", "AI service is not configured on this host")

    # Enforce per-member rate limit + policy/consent checks BEFORE charging shared workspace quota.
    if not member_rate_checked:
        check_member_attempt(me, "execute")

    ed = registry.edition()
    context = resolve_data_context(me, entities=entities, external_only=external_only, conn=conn)
    backends = default_backends(ed=ed)
    spec = registry.to_metamodel_spec(ed, backends=backends)
    scopes = {step.capability.required_consent_scope for step in ai_steps}
    subjects = context.subject_ids | {context.actor_id}
    consent_recs = ai_consents.load_consents_for_scopes(me["group_id"], subjects, scopes, conn=conn)

    def _narrow(c, ctx, allowed: frozenset[str]) -> frozenset[str]:
        out = policy_narrower(c, ctx, allowed) if policy_narrower else allowed
        if preferred_backend_id:
            return out & frozenset({preferred_backend_id})
        return out

    available = set()
    for step in ai_steps:
        decision = compute_allowed_backends(
            lattice=spec.lattice,
            floor=spec.floor,
            roles=spec.roles,
            backends=spec.backends,
            capability=step.capability,
            context=context,
            consents=consent_recs,
            policy_narrower=_narrow,
        )
        _require_allowed(decision)
        ready, _ = readiness.eligible(spec.backends, decision.allowed_backends, step.capability.required_quality)
        available.update(b.id for b in ready)

    if wait := limits.hit_rate(
        "ai_exec_group", str(me["group_id"]), rules.AI_REQUESTS_PER_HOUR_PER_GROUP, 3600, conn=conn
    ):
        raise web.too_many_tries(wait)

    active_executor = executor or HttpAIExecutor(service_url(), before_dispatch=before_dispatch)
    secret = _signing_secret() if executor is None else (_signing_secret() or "test-signing-secret-0123456789")
    runner = PipelineRunner(spec, active_executor, secret, available_backends=frozenset(available))

    def _handle_checkpoints(cp: HumanCheckpoint, _st: Mapping[str, Any]):
        if cp.kind == CheckpointKind.PREVIEW_BEFORE_SEND:
            if prompt_override is not None and cp.prompt_key:
                return {cp.prompt_key: prompt_override}
            return {}
        if cp.kind == CheckpointKind.DRAFT_APPROVAL:
            return None
        return {}

    result = runner.run(
        pipeline,
        initial_state,
        context,
        consent_recs,
        checkpoint_handler=_handle_checkpoints,
        policy_narrower=_narrow,
    )

    if result.status == StepStatus.VETOED and result.veto:
        raise web.ApiError(422, result.veto.code, result.veto.reason)
    if result.status == StepStatus.UNAVAILABLE:
        raise web.ApiError(503, "assistant_unavailable", "AI service is currently unavailable")
    if result.status == StepStatus.ERROR:
        raise web.ApiError(502, "invalid_ai_output", "AI output did not match the strict schema")

    output_key = ai_steps[-1].output_key
    backend_id = result.trace.backends_used[-1] if result.trace.backends_used else ""
    return ExecuteOutcome(
        backend_id=backend_id,
        effective_sensitivity=context.effective_sensitivity(spec.lattice),
        draft=result.state.get(output_key),
        result=result,
    )

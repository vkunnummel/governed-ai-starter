"""Core AI orchestration seam: preview (zero outbound calls), execute (HMAC envelope), and HTTP transport."""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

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
    KeyHolder,
    PolicyNarrower,
    QualityTier,
    compute_allowed_backends,
)

from governed_core import limits, regions, registry, roles, rules, web
from governed_core.ai import consents as ai_consents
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


@dataclass(frozen=True)
class ExecuteOutcome:
    backend_id: str
    effective_sensitivity: str
    draft: Any = None
    result: PipelineResult | None = None


def _service_url() -> str:
    return os.environ.get("AI_SERVICE_URL", "").strip().rstrip("/")


def _signing_secret() -> str:
    return os.environ.get("AI_SHARED_SECRET", "").strip()


def configured() -> bool:
    """Return True iff AI_SERVICE_URL and a valid AI_SHARED_SECRET (>=16 bytes) are configured."""
    return bool(_service_url()) and len(_signing_secret().encode("utf-8")) >= 16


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
    specs: list[BackendSpec] = []

    if os.environ.get("AI_LOCAL_SERVER_ENABLED", "0").strip() == "1":
        specs.append(
            BackendSpec(
                id="local_vllm",
                kind=BackendKind.LOCAL_SERVER,
                region=floor.region_id,
                key_holder=KeyHolder.NONE,
                max_sensitivity=lvls.restricted,
                quality_tier=QualityTier.BASELINE,
                privacy_rank=4,
                cost_rank=0,
                available=True,
            )
        )

    specs.append(
        BackendSpec(
            id=f"regional_{floor.region_id}",
            kind=BackendKind.REGIONAL_CLOUD,
            region=floor.region_id,
            key_holder=KeyHolder.EGRESS_PROXY,
            max_sensitivity=lvls.restricted,
            quality_tier=QualityTier.BASELINE,
            privacy_rank=3,
            cost_rank=2,
            available=True,
        )
    )

    if os.environ.get("AI_NON_REGIONAL_ENABLED", "0").strip() == "1":
        specs.append(
            BackendSpec(
                id="non_regional_cloud",
                kind=BackendKind.NON_REGIONAL_CLOUD,
                region=None,
                key_holder=KeyHolder.EGRESS_PROXY,
                max_sensitivity=lvls.shared,
                quality_tier=QualityTier.BASELINE,
                privacy_rank=1,
                cost_rank=3,
                requires_non_regional_consent=True,
                available=True,
            )
        )

    return tuple(specs)


class HttpAIExecutor:
    """HTTP transport sending canonical HMAC SignedEnvelopes to the stateless AI runtime."""

    def __init__(self, service_url: str, *, http_client: Any | None = None) -> None:
        self._url = service_url.rstrip("/")
        self._client = http_client

    def _get_client(self) -> Any:
        return self._client if self._client is not None else _get_shared_http_client()

    def execute(self, envelope: SignedEnvelope, backend: BackendSpec) -> tuple[str, Mapping[str, Any]]:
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


def run_preview(
    pipeline: Pipeline,
    initial_state: Mapping[str, Any],
    me: dict[str, Any],
    *,
    entities: Sequence[EntityRef] = (),
    external_only: bool = False,
    policy_narrower: PolicyNarrower | None = None,
    conn: Any = None,
) -> PreviewOutcome:
    """Run deterministic pre-steps and policy solver up to PREVIEW_BEFORE_SEND (zero AI calls)."""
    if roles.is_managed(me):
        raise web.ApiError(403, "managed_role_forbidden", "Managed accounts cannot use AI")
    ai_steps = _require_registered_pipeline(pipeline)
    _check_pipeline_permissions(me, ai_steps)
    if wait := limits.hit_rate("ai_preview", str(me["id"]), rules.AI_PREVIEWS_PER_MINUTE, 60, conn=conn):
        raise web.too_many_tries(wait)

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
    if not decision.allowed_backends:
        if any(r == "actor_consent_missing" for r in decision.reasons.values()):
            raise web.ApiError(403, "ai_consent_required", "Enable your personal AI consent first")
        raise web.ApiError(403, "ai_not_allowed", "AI execution is not allowed for this request")

    has_preview_cp = any(
        isinstance(s, HumanCheckpoint) and s.kind == CheckpointKind.PREVIEW_BEFORE_SEND
        for s in pipeline.steps
    )
    if not has_preview_cp:
        return PreviewOutcome(
            preview_text="",
            allowed_backends=tuple(sorted(decision.allowed_backends)),
            effective_sensitivity=decision.effective_sensitivity,
            configured=configured(),
        )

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
    return PreviewOutcome(
        preview_text=text,
        allowed_backends=tuple(sorted(decision.allowed_backends)),
        effective_sensitivity=decision.effective_sensitivity,
        configured=configured(),
    )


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
    conn: Any = None,
) -> ExecuteOutcome:
    """Run the governed server-proxied AI pipeline up to DRAFT_APPROVAL / completion (zero DB writes)."""
    if roles.is_managed(me):
        raise web.ApiError(403, "managed_role_forbidden", "Managed accounts cannot use AI")
    ai_steps = _require_registered_pipeline(pipeline)
    _check_pipeline_permissions(me, ai_steps)

    if executor is None and not configured():
        raise web.ApiError(503, "assistant_unavailable", "AI service is not configured on this host")

    # Enforce per-member rate limit + policy/consent checks BEFORE charging shared workspace quota.
    if wait := limits.hit_rate("ai_exec_member", str(me["id"]), rules.AI_REQUESTS_PER_HOUR, 3600, conn=conn):
        raise web.too_many_tries(wait)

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
        if not decision.allowed_backends:
            if any(r == "actor_consent_missing" for r in decision.reasons.values()):
                raise web.ApiError(403, "ai_consent_required", "Enable your personal AI consent first")
            raise web.ApiError(403, "ai_not_allowed", "No allowed AI backend satisfies policy for this request")

    if wait := limits.hit_rate(
        "ai_exec_group", str(me["group_id"]), rules.AI_REQUESTS_PER_HOUR_PER_GROUP, 3600, conn=conn
    ):
        raise web.too_many_tries(wait)

    active_executor = executor or HttpAIExecutor(_service_url())
    secret = _signing_secret() if executor is None else (_signing_secret() or "test-signing-secret-0123456789")
    runner = PipelineRunner(spec, active_executor, secret)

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

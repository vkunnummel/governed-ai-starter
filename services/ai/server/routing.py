"""Deterministic, policy-free server backend selection strictly inside SignedEnvelope.allowed_backends.

The platform core computes and signs ``envelope.allowed_backends`` using the
edition's sensitivity lattice, consent records, and jurisdiction floor. This
runtime remains lattice-agnostic by echoing ``envelope.effective_sensitivity``
onto runtime descriptors and enforcing ``assert_backend_allowed`` fail-closed.
"""

from __future__ import annotations

from governed_metamodel import (
    BackendKind,
    BackendSpec,
    KeyHolder,
    QualityTier,
    SignedEnvelope,
    assert_backend_allowed,
    select_backend,
)

from server.settings import Settings


def build_runtime_backends(
    envelope: SignedEnvelope,
    settings: Settings,
    *,
    available_ids: frozenset[str],
) -> tuple[BackendSpec, ...]:
    """Build the runtime server backend catalog available for this signed request."""
    lvl = envelope.effective_sensitivity
    return (
        BackendSpec(
            id=settings.local_backend_id,
            kind=BackendKind.LOCAL_SERVER,
            region=settings.region,
            key_holder=KeyHolder.NONE,
            max_sensitivity=lvl,
            quality_tier=QualityTier.STANDARD,
            privacy_rank=4,
            cost_rank=0,
            available=settings.local_backend_id in available_ids,
        ),
        BackendSpec(
            id=settings.regional_backend_id,
            kind=BackendKind.REGIONAL_CLOUD,
            region=settings.region,
            key_holder=KeyHolder.EGRESS_PROXY,
            max_sensitivity=lvl,
            quality_tier=QualityTier.BASELINE,
            privacy_rank=3,
            cost_rank=2,
            available=settings.regional_backend_id in available_ids,
        ),
        BackendSpec(
            id=settings.non_regional_backend_id,
            kind=BackendKind.NON_REGIONAL_CLOUD,
            region=None,
            key_holder=KeyHolder.EGRESS_PROXY,
            max_sensitivity=lvl,
            quality_tier=QualityTier.BASELINE,
            privacy_rank=1,
            cost_rank=3,
            requires_non_regional_consent=True,
            available=settings.non_regional_backend_id in available_ids,
        ),
    )


def choose_backend(
    envelope: SignedEnvelope,
    settings: Settings,
    *,
    available_ids: frozenset[str],
) -> BackendSpec | None:
    """Select the best allowed server backend and verify membership fail-closed."""
    if not envelope.allowed_backends:
        return None
    catalog = build_runtime_backends(envelope, settings, available_ids=available_ids)
    chosen = select_backend(
        catalog,
        envelope.allowed_backends,
        envelope.required_quality,
    )
    if chosen is None:
        return None
    assert_backend_allowed(envelope, chosen.id)
    return chosen

"""Deterministic, policy-free server backend selection strictly inside SignedEnvelope.allowed_backends.

The platform core computes and signs ``envelope.allowed_backends`` using the
edition's sensitivity lattice, consent records, and jurisdiction floor. This
runtime remains lattice-agnostic by echoing ``envelope.effective_sensitivity``
onto runtime descriptors and enforcing ``assert_backend_allowed`` fail-closed.
"""

from __future__ import annotations

from governed_metamodel import (
    BackendSpec,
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
    return tuple(
        route.spec(envelope.effective_sensitivity, available=route.id in available_ids)
        for route in settings.routes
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
    if chosen is None or chosen.destination_id != envelope.destination_id:
        return None
    assert_backend_allowed(envelope, chosen.id)
    return chosen

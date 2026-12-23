"""Consent-before-the-floor policy solver and deterministic server backend routing.

Core invariants enforced fail-closed:
1. ``MANAGED`` roles never receive AI access regardless of consent.
2. AI is off by default: every consentable subject represented in ``DataContext``
   (plus the invoking actor) must hold explicit consent.
3. Floor-locked sensitivity levels (e.g. ``restricted``, ``phi``) never leave
   local or in-region server backends, regardless of consent.
4. Non-regional server backends require unanimous explicit ``allow_non_regional``
   consent from *every* subject represented in ``DataContext``.
5. Policy narrowing is strictly monotonic (``base_allowed & narrowed``).
6. Deterministic routing (privacy -> cost -> quality -> id) never falls back
   outside ``allowed_backends``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from types import MappingProxyType

from governed_metamodel.capabilities import AICapability, QualityTier
from governed_metamodel.lattice import SensitivityLattice
from governed_metamodel.roles import JurisdictionFloor, RoleCategory, RoleSpec
from governed_metamodel.secret_files import validate_ident


def destination_fingerprint(*fields: str) -> str:
    """Compute a deterministic SHA-256 fingerprint binding a backend to its concrete deployment."""
    return hashlib.sha256(json.dumps(list(fields)).encode("utf-8")).hexdigest()


class BackendKind(StrEnum):
    """Server-executed AI backend trust tiers."""

    LOCAL_SERVER = "local_server"
    REGIONAL_CLOUD = "regional_cloud"
    NON_REGIONAL_CLOUD = "non_regional_cloud"


class KeyHolder(StrEnum):
    """Where upstream provider credentials reside (never inside app or AI runtime)."""

    NONE = "none"
    EGRESS_PROXY = "egress_proxy"


@dataclass(frozen=True)
class BackendSpec:
    """Trust profile and routing metadata for one server-proxied AI backend."""

    id: str
    kind: BackendKind
    region: str | None
    key_holder: KeyHolder
    max_sensitivity: str
    quality_tier: QualityTier
    privacy_rank: int
    cost_rank: int
    requires_non_regional_consent: bool = False
    available: bool = True
    destination_id: str = ""
    label: str = ""

    def __post_init__(self) -> None:
        validate_ident(self.id, "backend id")
        if not isinstance(self.kind, BackendKind):
            raise TypeError(f"invalid backend kind: {self.kind!r}")
        if not isinstance(self.key_holder, KeyHolder):
            raise TypeError(f"invalid key_holder: {self.key_holder!r}")
        if not isinstance(self.quality_tier, QualityTier):
            raise TypeError(f"invalid quality_tier: {self.quality_tier!r}")
        if self.region is not None:
            validate_ident(self.region, f"region on backend {self.id!r}")

        if (
            self.kind in (BackendKind.REGIONAL_CLOUD, BackendKind.NON_REGIONAL_CLOUD)
            and self.key_holder != KeyHolder.EGRESS_PROXY
        ):
            raise ValueError(
                f"cloud backend {self.id!r} must isolate credentials in KeyHolder.EGRESS_PROXY"
            )
        if self.kind == BackendKind.REGIONAL_CLOUD and not self.region:
            raise ValueError(f"regional_cloud backend {self.id!r} must declare a region")
        if self.kind == BackendKind.NON_REGIONAL_CLOUD and not self.requires_non_regional_consent:
            raise ValueError(
                f"non_regional_cloud backend {self.id!r} must set requires_non_regional_consent=True"
            )


@dataclass(frozen=True)
class ConsentRecord:
    """Revocable, explicit consent record for one subject and scope."""

    subject_id: str
    scope: str
    granted: bool
    allow_non_regional: bool = False
    allowed_backend_kinds: frozenset[BackendKind] | None = None
    policy_version: str = "1"

    def __post_init__(self) -> None:
        if not self.subject_id or not self.subject_id.strip():
            raise ValueError("consent subject_id must be non-empty")
        validate_ident(self.scope, "consent scope")
        if self.allowed_backend_kinds is not None:
            object.__setattr__(self, "allowed_backend_kinds", frozenset(self.allowed_backend_kinds))


@dataclass(frozen=True)
class DataContext:
    """Runtime row-level context resolved by the platform before calling AI."""

    actor_id: str
    actor_role: str
    subject_ids: frozenset[str]
    sensitivity_levels: frozenset[str]
    is_external_only: bool = False
    # Optional subset of subject_ids eligible to hold personal consent (e.g. non-managed
    # co-editors when a row also involves a non-consentable MANAGED subject).
    # When None, ALL subject_ids must hold consent (even on floor-locked levels).
    consentable_subject_ids: frozenset[str] | None = None

    def __post_init__(self) -> None:
        if not self.actor_id or not self.actor_id.strip():
            raise ValueError("actor_id must be non-empty")
        object.__setattr__(self, "subject_ids", frozenset(self.subject_ids))
        object.__setattr__(self, "sensitivity_levels", frozenset(self.sensitivity_levels))
        if self.consentable_subject_ids is not None:
            object.__setattr__(
                self, "consentable_subject_ids", frozenset(self.consentable_subject_ids)
            )
        if not self.sensitivity_levels:
            raise ValueError("DataContext must specify at least one sensitivity level")

    def effective_sensitivity(self, lattice: SensitivityLattice) -> str:
        """Compute the least upper bound across all input sensitivity levels."""
        return lattice.join_all(self.sensitivity_levels)


PolicyNarrower = Callable[[AICapability, DataContext, frozenset[str]], frozenset[str]]


@dataclass(frozen=True)
class PolicyDecision:
    """Zero-PII output of ``compute_allowed_backends``."""

    allowed_backends: frozenset[str]
    effective_sensitivity: str
    reasons: Mapping[str, str]

    def __post_init__(self) -> None:
        object.__setattr__(self, "allowed_backends", frozenset(self.allowed_backends))
        object.__setattr__(self, "reasons", MappingProxyType(dict(self.reasons)))


def _merge_consents_fail_closed(first: ConsentRecord, second: ConsentRecord) -> ConsentRecord:
    """Intersect duplicate consent records fail-closed (a denial always wins)."""
    if first.allowed_backend_kinds is None:
        kinds = second.allowed_backend_kinds
    elif second.allowed_backend_kinds is None:
        kinds = first.allowed_backend_kinds
    else:
        kinds = first.allowed_backend_kinds & second.allowed_backend_kinds
    return ConsentRecord(
        subject_id=first.subject_id,
        scope=first.scope,
        granted=first.granted and second.granted,
        allow_non_regional=first.allow_non_regional and second.allow_non_regional,
        allowed_backend_kinds=kinds,
        policy_version=first.policy_version,
    )


def _index_consents(
    consents: Sequence[ConsentRecord] | Mapping[str, ConsentRecord],
    scope: str,
) -> dict[str, ConsentRecord]:
    if isinstance(consents, Mapping):
        indexed: dict[str, ConsentRecord] = {}
        for sid, rec in consents.items():
            if sid != rec.subject_id:
                raise ValueError(
                    f"consent mapping key {sid!r} does not match record subject_id {rec.subject_id!r}"
                )
            if rec.scope == scope:
                indexed[sid] = rec
        return indexed
    indexed = {}
    for rec in consents:
        if rec.scope != scope:
            continue
        existing = indexed.get(rec.subject_id)
        indexed[rec.subject_id] = (
            rec if existing is None else _merge_consents_fail_closed(existing, rec)
        )
    return indexed


def _lattice_bottoms(lattice: SensitivityLattice) -> frozenset[str]:
    return frozenset(
        lvl for lvl in lattice.levels
        if all(other == lvl or not lattice.dominates(lvl, other) for other in lattice.levels)
    )


def compute_allowed_backends(
    *,
    lattice: SensitivityLattice,
    floor: JurisdictionFloor,
    roles: Mapping[str, RoleSpec],
    backends: Sequence[BackendSpec],
    capability: AICapability,
    context: DataContext,
    consents: Sequence[ConsentRecord] | Mapping[str, ConsentRecord],
    policy_narrower: PolicyNarrower | None = None,
) -> PolicyDecision:
    """Compute the fail-closed set of allowed backend IDs for a request."""
    effective = context.effective_sensitivity(lattice)
    reasons: dict[str, str] = {}

    def deny_all(code: str) -> PolicyDecision:
        return PolicyDecision(
            allowed_backends=frozenset(),
            effective_sensitivity=effective,
            reasons={b.id: code for b in backends},
        )

    role = roles.get(context.actor_role)
    if role is None:
        return deny_all("unknown_role")
    if role.category == RoleCategory.MANAGED:
        return deny_all("managed_role_forbidden")
    if capability.permission not in role.permissions:
        return deny_all("missing_permission")

    if capability.external_only:
        if not context.is_external_only or context.subject_ids:
            return deny_all("external_only_violation")
        bottoms = _lattice_bottoms(lattice)
        if not any(lattice.can_flow(effective, bot) for bot in bottoms):
            return deny_all("external_only_sensitivity_violation")

    scoped_consents = _index_consents(consents, capability.required_consent_scope)
    actor_consent = scoped_consents.get(context.actor_id)
    if actor_consent is None or not actor_consent.granted:
        return deny_all("actor_consent_missing")

    floor_locked = any(lattice.dominates(effective, lvl) for lvl in floor.floor_locked_levels)

    # Unanimous regional/local consent across all consentable subjects (defaults to all subject_ids).
    if context.consentable_subject_ids is not None:
        required_subjects = context.consentable_subject_ids | {context.actor_id}
    else:
        required_subjects = context.subject_ids | {context.actor_id}

    for sid in required_subjects:
        rec = scoped_consents.get(sid)
        if rec is None or not rec.granted:
            return deny_all("subject_consent_missing")

    non_regional_subjects = context.subject_ids | {context.actor_id}

    core_allowed: set[str] = set()
    for backend in backends:
        if not lattice.can_flow(effective, backend.max_sensitivity):
            reasons[backend.id] = "sensitivity_exceeds_backend"
            continue

        if any(
            (rec := scoped_consents.get(sid)) is not None
            and rec.allowed_backend_kinds is not None
            and backend.kind not in rec.allowed_backend_kinds
            for sid in required_subjects
        ):
            reasons[backend.id] = "backend_kind_not_consented"
            continue

        if (
            backend.kind in (BackendKind.REGIONAL_CLOUD, BackendKind.LOCAL_SERVER)
            and backend.region is not None
            and backend.region not in floor.allowed_regions
        ):
            reasons[backend.id] = "backend_outside_region"
            continue

        leaves_floor = (
            backend.requires_non_regional_consent
            or backend.kind == BackendKind.NON_REGIONAL_CLOUD
        )
        if leaves_floor:
            if floor_locked:
                reasons[backend.id] = "floor_locked_sensitivity"
                continue
            unanimous = True
            for sid in non_regional_subjects:
                rec = scoped_consents.get(sid)
                if rec is None or not rec.granted or not rec.allow_non_regional:
                    unanimous = False
                    break
                if rec.allowed_backend_kinds is not None and backend.kind not in rec.allowed_backend_kinds:
                    unanimous = False
                    break
            if not unanimous:
                reasons[backend.id] = "unanimous_non_regional_consent_required"
                continue

        core_allowed.add(backend.id)

    final_allowed = frozenset(core_allowed)
    if policy_narrower is not None:
        narrowed = frozenset(policy_narrower(capability, context, final_allowed))
        excluded_by_policy = final_allowed - narrowed
        for bid in excluded_by_policy:
            reasons[bid] = "narrowed_by_policy"
        final_allowed = final_allowed & narrowed

    return PolicyDecision(
        allowed_backends=final_allowed,
        effective_sensitivity=effective,
        reasons=reasons,
    )


def select_backend(
    backends: Sequence[BackendSpec],
    allowed_backends: Iterable[str],
    required_quality: QualityTier,
    *,
    available_ids: frozenset[str] | None = None,
) -> BackendSpec | None:
    """Deterministically select the best allowed server backend (privacy -> cost -> quality -> id).

    Never falls back outside ``allowed_backends``. Returns ``None`` if no
    eligible backend is available.
    """
    allowed_set = frozenset(allowed_backends)
    eligible = [
        b for b in backends
        if b.id in allowed_set
        and b.available
        and (available_ids is None or b.id in available_ids)
        and b.quality_tier.rank >= required_quality.rank
    ]
    if not eligible:
        return None
    eligible.sort(key=lambda b: (-b.privacy_rank, b.cost_rank, -b.quality_tier.rank, b.id))
    return eligible[0]

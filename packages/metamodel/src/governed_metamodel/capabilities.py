"""Effect-typed AI capabilities and strict Pydantic output contracts.

No autonomous-write authority exists in the type system: AI capabilities may
only produce ``DRAFT`` (human reviews and applies) or ``ADVISORY`` /
``DETERMINISTIC`` (deterministic checks decide). ``GUARDIAN`` capabilities are
structurally restricted to external content only (``external_only=True``, zero
catalogue inputs).
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from pydantic import BaseModel, ConfigDict

from governed_metamodel.data import FieldRef
from governed_metamodel.secret_files import validate_ident


class StrictModel(BaseModel):
    """Base schema for every AI output: immutable, trimmed, unknown fields rejected."""

    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=True)


class Authority(StrEnum):
    """Permitted effect/authority levels. Autonomous writes are unrepresentable."""

    DETERMINISTIC = "deterministic"
    DRAFT = "draft"
    ADVISORY = "advisory"


class CapabilityRole(StrEnum):
    """High-level functional roles for constrained AI capabilities."""

    ASSISTANT = "assistant"
    GUARDIAN = "guardian"


class QualityTier(StrEnum):
    """Ordered model capability tiers used by deterministic backend routing."""

    TINY = "tiny"
    STANDARD = "standard"
    BASELINE = "baseline"

    @property
    def rank(self) -> int:
        return _QUALITY_RANKS[self]


_QUALITY_RANKS: dict[QualityTier, int] = {
    QualityTier.TINY: 1,
    QualityTier.STANDARD: 2,
    QualityTier.BASELINE: 3,
}

_ROLE_AUTHORITIES: dict[CapabilityRole, frozenset[Authority]] = {
    CapabilityRole.ASSISTANT: frozenset({Authority.DRAFT}),
    CapabilityRole.GUARDIAN: frozenset({Authority.ADVISORY, Authority.DETERMINISTIC}),
}


@dataclass(frozen=True)
class AICapability:
    """Declarative specification of a single constrained AI capability."""

    id: str
    role: CapabilityRole
    authority: Authority
    permission: str
    output_schema: type[StrictModel]
    inputs: tuple[FieldRef, ...] = ()
    external_only: bool = False
    required_quality: QualityTier = QualityTier.STANDARD
    required_consent_scope: str = "ai_assistant"

    def __post_init__(self) -> None:
        validate_ident(self.id, "capability id")
        if not isinstance(self.role, CapabilityRole):
            raise TypeError(f"invalid capability role: {self.role!r}")
        if not isinstance(self.authority, Authority):
            raise TypeError(f"invalid authority: {self.authority!r}")
        validate_ident(self.permission, "permission name")
        if not isinstance(self.required_quality, QualityTier):
            raise TypeError(f"invalid quality tier: {self.required_quality!r}")
        validate_ident(self.required_consent_scope, "consent scope")

        inputs = tuple(self.inputs)
        object.__setattr__(self, "inputs", inputs)

        if (
            not isinstance(self.output_schema, type)
            or not issubclass(self.output_schema, StrictModel)
            or self.output_schema is StrictModel
        ):
            raise ValueError(
                f"capability {self.id!r} output_schema must be a concrete subclass of StrictModel"
            )

        allowed_auth = _ROLE_AUTHORITIES[self.role]
        if self.authority not in allowed_auth:
            raise ValueError(
                f"capability {self.id!r} with role {self.role.value!r} cannot hold authority "
                f"{self.authority.value!r} (allowed: {sorted(a.value for a in allowed_auth)})"
            )

        if self.role == CapabilityRole.GUARDIAN:
            if not self.external_only:
                raise ValueError(
                    f"guardian capability {self.id!r} must declare external_only=True"
                )
            if inputs:
                raise ValueError(
                    f"guardian capability {self.id!r} must declare zero internal table inputs"
                )

        if self.external_only and inputs:
            raise ValueError(
                f"external_only capability {self.id!r} cannot declare internal table inputs"
            )

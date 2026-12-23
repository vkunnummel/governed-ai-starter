"""Deployment-specific AI destination parsing for governed_core (kept outside M2 metamodel)."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import urlsplit

from governed_metamodel.capabilities import QualityTier
from governed_metamodel.policy import BackendKind, BackendSpec, KeyHolder, destination_fingerprint
from governed_metamodel.secret_files import IDENT_RE

MOCK = "http://mock-llm:8080"
DEFAULT_REGIONAL_PROXY = "http://ai-proxy:8080"


@dataclass(frozen=True)
class Destination:
    id: str
    kind: BackendKind
    region: str
    url: str
    model: str
    quality: QualityTier
    approval: str = ""

    @property
    def fingerprint(self) -> str:
        # Distinguish two deployments even if both use the same backend ID.
        return destination_fingerprint(
            self.id, self.kind, self.region, self.url, self.model, self.quality, self.approval,
        )

    @property
    def label(self) -> str:
        if self.url == MOCK:
            return f"Development mock · {self.id} · {self.model}"
        if self.approval:
            region, deployment, endpoint, model = self.approval.split("|")
            return f"Regional · {region} · {deployment} · {urlsplit(endpoint).hostname} · {model}"
        kind = "Local" if self.kind == BackendKind.LOCAL_SERVER else "Non-regional cloud"
        return f"{kind} · {self.id} · {self.model}"

    def spec(self, maximum: str, *, available: bool) -> BackendSpec:
        local = self.kind == BackendKind.LOCAL_SERVER
        global_cloud = self.kind == BackendKind.NON_REGIONAL_CLOUD
        return BackendSpec(
            id=self.id, kind=self.kind, region=None if global_cloud else self.region,
            key_holder=KeyHolder.NONE if local else KeyHolder.EGRESS_PROXY,
            max_sensitivity=maximum, quality_tier=self.quality,
            privacy_rank=4 if local else (1 if global_cloud else 3),
            cost_rank=0 if local else (3 if global_cloud else 2),
            requires_non_regional_consent=global_cloud, available=available,
            destination_id=self.fingerprint if self.url else "", label=self.label,
        )


def _approval(env: Mapping[str, str], region: str, url: str, model: str) -> str:
    if not url or url == MOCK:
        return ""
    if url != DEFAULT_REGIONAL_PROXY:
        raise ValueError("AI_EGRESS_PROXY_URL must use the bundled regional proxy or development mock")
    deployment = env.get("AI_REGIONAL_DEPLOYMENT", "")
    host = env.get("AI_UPSTREAM_HOST", "")
    if not re.fullmatch(r"[a-z0-9.-]+", host) or host not in {
        h.strip() for h in env.get("AI_ALLOWED_UPSTREAM_HOSTS", "").split(",")
    }:
        raise ValueError("AI_UPSTREAM_HOST must be an allowlisted hostname")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", deployment):
        raise ValueError("Set AI_REGIONAL_DEPLOYMENT to the approved deployment identifier")
    expected = f"{region}|{deployment}|https://{host}:443/v1/chat/completions|{model}"
    if env.get("AI_REGIONAL_APPROVAL") != expected:
        raise ValueError("AI_REGIONAL_APPROVAL must match region, deployment, endpoint and model")
    return expected


def destinations(env: Mapping[str, str], region: str) -> tuple[Destination, ...]:
    """Parse the three server-proxied adapter slots for the bundled deployment."""
    slots = (
        ("LOCAL", "local_vllm", BackendKind.LOCAL_SERVER, "AI_LOCAL_SERVER_URL", "local-model"),
        ("REGIONAL", f"regional_{region}", BackendKind.REGIONAL_CLOUD, "AI_EGRESS_PROXY_URL", "demo-model"),
        ("NON_REGIONAL", "non_regional_cloud", BackendKind.NON_REGIONAL_CLOUD,
         "AI_NON_REGIONAL_PROXY_URL", "frontier-model"),
    )
    result: list[Destination] = []
    for slot, default_id, kind, key, default_model in slots:
        bid = env.get(f"AI_{slot}_BACKEND_ID", default_id).strip()
        if not IDENT_RE.fullmatch(bid) or any(d.id == bid for d in result):
            raise ValueError("Backend IDs must be valid, distinct identifiers")
        url = env.get(key, "").strip().rstrip("/")
        if url:
            parts = urlsplit(url)
            if slot != "REGIONAL" and parts.hostname == "ai-proxy":
                raise ValueError(f"{key} cannot reuse the regional proxy")
            if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                    or parts.query or parts.fragment or parts.port == 0 or any(c.isspace() for c in url)):
                raise ValueError(f"{key} must be an HTTP(S) URL without credentials, query or fragment")
        model = env.get(f"AI_{slot}_MODEL", default_model).strip()
        if not re.fullmatch(r"[A-Za-z0-9_./:+-]{1,128}", model):
            raise ValueError(f"Invalid AI_{slot}_MODEL")
        tier = QualityTier(env.get("AI_LOCAL_QUALITY", "standard")) if slot == "LOCAL" else QualityTier.BASELINE
        approval = _approval(env, region, url, model) if slot == "REGIONAL" else ""
        result.append(Destination(bid, kind, region, url, model, tier, approval))
    return tuple(result)

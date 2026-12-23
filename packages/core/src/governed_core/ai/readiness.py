"""Short-lived adapter inventory. A preview never contacts the inference service."""

import asyncio
import time

import httpx
from governed_metamodel.policy import BackendKind, BackendSpec, QualityTier

from governed_core import web

_snapshot: tuple[float, dict[str, str]] = (0, {})


async def refresh(client: httpx.AsyncClient, service_url: str) -> None:
    global _snapshot
    routes = {}
    try:
        response = await client.get(f"{service_url}/health/ready")
        response.raise_for_status()
        data = response.json()
        if isinstance(data, dict) and data.get("ready") is True and isinstance(data.get("destinations"), dict):
            routes = data["destinations"]
    except (httpx.HTTPError, ValueError):
        pass  # An unreachable or incompatible service has no usable destinations.
    _snapshot = (time.monotonic() + 15, routes)


async def monitor(service_url: str) -> None:
    global _snapshot
    try:
        async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
            while True:
                await refresh(client, service_url)
                await asyncio.sleep(5)
    finally:
        _snapshot = (0, {})


def _matches_inventory(backend: BackendSpec) -> bool:
    deadline, inventory = _snapshot
    return backend.available and (
        not backend.destination_id or
        (time.monotonic() < deadline and inventory.get(backend.id) == backend.destination_id)
    )


def available(backends: tuple[BackendSpec, ...], quality: QualityTier) -> bool:
    """A service availability hint only. Per-note policy is evaluated during preview and execution."""
    return any(b.quality_tier.rank >= quality.rank and _matches_inventory(b) for b in backends)


def eligible(
    backends: tuple[BackendSpec, ...], allowed: frozenset[str], quality: QualityTier,
) -> tuple[tuple[BackendSpec, ...], str | None]:
    ready = []
    warning = None
    for backend in backends:
        if backend.id not in allowed:
            continue
        local = backend.kind == BackendKind.LOCAL_SERVER
        if not _matches_inventory(backend):
            if local:
                warning = "Local inference is unavailable. Check the adapter and its configuration."
        elif backend.quality_tier.rank < quality.rank:
            if local:
                warning = f"Local inference offers {backend.quality_tier.value} quality. This task requires {quality.value}."
        else:
            ready.append(backend)
    if not ready:
        raise web.ApiError(503, "assistant_unavailable", warning or "No matching AI destination is ready.")
    return tuple(ready), warning

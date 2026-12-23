"""Stateless, edition-blind FastAPI inference server (server-proxied backends only)."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from collections.abc import Mapping
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Protocol

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import JSONResponse
from governed_metamodel import (
    BackendNotAllowedError,
    EnvelopeError,
    EnvelopeExpiredError,
    EnvelopeSignatureError,
    SignedEnvelope,
    verify_envelope,
)
from starlette.exceptions import HTTPException as StarletteHTTPException

from server.adapters import (
    RegionalOpenAIAdapter,
    StructuredLLMTask,
    TaskPayloadError,
    UpstreamAdapterError,
    sanitize_output,
)
from server.routing import choose_backend
from server.settings import Settings

log = logging.getLogger("governed_ai")

DEFAULT_ERROR_CODES = {
    400: "bad_request",
    401: "unauthorized",
    404: "not_found",
    405: "method_not_allowed",
    413: "too_large",
    415: "unsupported_type",
    422: "invalid_request",
}


class ServerAdapter(Protocol):
    def execute(self, task: StructuredLLMTask) -> dict: ...
    def close(self) -> None: ...


class ReplayCache:
    """Bounded thread-safe TTL cache blocking SignedEnvelope request_id replays."""

    def __init__(self, max_entries: int = 10_000) -> None:
        self._max_entries = max_entries
        self._lock = threading.Lock()
        self._seen: dict[str, int] = {}

    def register(self, request_id: str, expires_at: int, *, now: int | None = None) -> bool:
        current = int(time.time()) if now is None else int(now)
        with self._lock:
            expired = [rid for rid, exp in self._seen.items() if exp < current]
            for rid in expired:
                del self._seen[rid]
            if request_id in self._seen:
                return False
            if len(self._seen) >= self._max_entries:
                oldest = min(self._seen, key=self._seen.__getitem__)
                del self._seen[oldest]
            self._seen[request_id] = expires_at
            return True


class MonthlyBudgetTracker:
    """In-memory per-UTC-month request cap protecting against runaway server spend."""

    def __init__(self, cap: int) -> None:
        self._cap = cap
        self._lock = threading.Lock()
        self._month = _current_utc_month()
        self._count = 0

    def _rollover_locked(self) -> None:
        now_month = _current_utc_month()
        if now_month != self._month:
            self._month = now_month
            self._count = 0

    def has_capacity(self) -> bool:
        if self._cap <= 0:
            return True
        with self._lock:
            self._rollover_locked()
            return self._count < self._cap

    def consume(self) -> bool:
        if self._cap <= 0:
            return True
        with self._lock:
            self._rollover_locked()
            if self._count >= self._cap:
                return False
            self._count += 1
            return True


def _current_utc_month() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


def fail(status: int, code: str, headers: dict[str, str] | None = None) -> JSONResponse:
    out = JSONResponse({"error": {"code": code}}, status_code=status, headers=headers)
    out.headers["Cache-Control"] = "no-store"
    out.headers["X-Content-Type-Options"] = "nosniff"
    out.headers["X-Frame-Options"] = "DENY"
    return out


def create_app(
    settings: Settings,
    *,
    adapters: Mapping[str, ServerAdapter] | None = None,
) -> FastAPI:
    slot = threading.BoundedSemaphore(settings.max_connections)
    budget = MonthlyBudgetTracker(settings.monthly_request_cap)
    replays = ReplayCache()

    active_adapters: dict[str, ServerAdapter] = dict(adapters or {})
    owned_adapters: list[ServerAdapter] = []
    if adapters is None:
        for route in settings.routes:
            if route.url:
                inst = RegionalOpenAIAdapter(
                    route.url,
                    model=route.model,
                    approval=route.approval,
                    timeout_seconds=settings.regional_timeout_seconds,
                    max_tokens=settings.regional_max_tokens,
                    temperature=settings.regional_temperature,
                )
                active_adapters[route.id] = inst
                owned_adapters.append(inst)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            for inst in owned_adapters:
                inst.close()

    app = FastAPI(
        title="governed-ai-runtime",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.slot = slot
    app.state.budget = budget
    app.state.replays = replays
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        return response

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, exc: StarletteHTTPException):
        return fail(exc.status_code, DEFAULT_ERROR_CODES.get(exc.status_code, "error"), exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _exc: RequestValidationError):
        return fail(400, "bad_request")

    @app.exception_handler(Exception)
    async def server_error(_request: Request, _exc: Exception):
        return fail(500, "server_error")

    configured_ids = frozenset(route.id for route in settings.routes if route.id in active_adapters)

    def _unavailable_reason() -> str | None:
        if settings.budget_disabled:
            return "disabled"
        if not budget.has_capacity():
            return "budget_exhausted"
        if not configured_ids:
            return "no_adapters"
        return None

    @app.get("/health")
    @app.get("/health/live")
    async def live() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/health/ready")
    async def ready() -> JSONResponse:
        reason = _unavailable_reason()
        if reason:
            avail: list[str] = []
        else:
            ordered = sorted(configured_ids)

            def _check(bid: str) -> bool:
                adapter = active_adapters[bid]
                return not isinstance(adapter, RegionalOpenAIAdapter) or adapter.route_ready()

            checks = await asyncio.gather(*(run_in_threadpool(_check, bid) for bid in ordered))
            avail = [bid for bid, ok in zip(ordered, checks, strict=True) if ok]
        return JSONResponse({
            "ready": bool(avail),
            "reason": None if avail else reason or "no_healthy_adapters",
            "regional_configured": settings.regional_backend_id in avail,
            "configured_backends": avail,
            "destinations": {r.id: r.fingerprint for r in settings.routes if r.id in avail and r.url},
        }, status_code=200 if avail else 503)

    @app.post("/v1/execute")
    async def execute(request: Request):
        started = time.monotonic()

        content_type = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
        if content_type != "application/json":
            return fail(415, "unsupported_type")

        declared = request.headers.get("content-length")
        if declared is not None and (not declared.isdigit() or int(declared) > settings.max_body_bytes):
            return fail(413, "too_large")

        raw = bytearray()
        async for chunk in request.stream():
            raw += chunk
            if len(raw) > settings.max_body_bytes:
                return fail(413, "too_large")
        if not raw:
            return fail(400, "invalid_envelope")

        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return fail(400, "invalid_envelope")
        finally:
            raw.clear()

        if not isinstance(body, dict):
            return fail(400, "invalid_envelope")

        try:
            envelope = SignedEnvelope.from_dict(body)
            verify_envelope(envelope, settings.secrets, max_clock_skew=settings.max_clock_skew)
        except EnvelopeSignatureError:
            return fail(401, "invalid_signature")
        except EnvelopeExpiredError:
            return fail(401, "envelope_expired")
        except EnvelopeError:
            return fail(400, "invalid_envelope")

        if not replays.register(envelope.request_id, envelope.expires_at + settings.max_clock_skew):
            return fail(401, "envelope_replayed")

        try:
            task = StructuredLLMTask.from_payload(envelope.payload)
        except TaskPayloadError:
            return fail(400, "invalid_task_payload")

        # A previously ready inventory can still be cached by the app.
        if _unavailable_reason():
            return fail(503, "assistant_unavailable")
        try:
            chosen = choose_backend(
                envelope,
                settings,
                available_ids=configured_ids,
            )
        except BackendNotAllowedError:
            return fail(403, "backend_not_allowed")

        if chosen is None:
            return fail(503, "assistant_unavailable")

        adapter = active_adapters.get(chosen.id)
        if adapter is None:
            return fail(503, "assistant_unavailable")

        if not slot.acquire(blocking=False):
            return fail(503, "busy", {"Retry-After": "1"})
        try:
            if not budget.consume():
                return fail(503, "assistant_unavailable")
            raw_output = await run_in_threadpool(adapter.execute, task)
            output = sanitize_output(raw_output)
        except UpstreamAdapterError:
            elapsed_ms = int((time.monotonic() - started) * 1000)
            log.warning(
                "execute request_id=%s capability=%s backend=%s execution=server status=502 ms=%d",
                envelope.request_id,
                envelope.capability_id,
                chosen.id,
                elapsed_ms,
            )
            return fail(502, "upstream_error")
        finally:
            slot.release()

        elapsed_ms = int((time.monotonic() - started) * 1000)
        log.info(
            "execute request_id=%s capability=%s backend=%s execution=server status=200 ms=%d",
            envelope.request_id,
            envelope.capability_id,
            chosen.id,
            elapsed_ms,
        )
        return {
            "execution": "server",
            "backend_id": chosen.id,
            "output": output,
        }

    return app

"""FastAPI application factory: wires edition, region, security middleware, static client, and lifespan."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

from governed_core import ai, cookie_prefix, crypto, db, log_privacy, regions, registry, rules, web
from governed_core.ai import readiness, runtime
from governed_core.data_rights import routes as data_rights_routes
from governed_core.data_rights import trash as trash_mod
from governed_core.groups import db as groups_db
from governed_core.groups import routes as groups_routes
from governed_core.search import routes as search_routes
from governed_core.settings import Settings

API_PREFIX = "/api/v1"
CLEANUP_SECONDS = 3600
ALLOWED_CLIENT_EXTS: frozenset[str] = frozenset({
    ".html",
    ".js",
    ".css",
    ".svg",
    ".png",
    ".ico",
    ".woff2",
    ".json",
})

log = logging.getLogger("governed_core")


def validate_client_dir(client_dir: Path) -> Path:
    """Validate APP_CLIENT_DIR at startup: no symlinks, strict extension allowlist, requires index.html."""
    if client_dir.is_symlink() or not client_dir.is_dir():
        raise ValueError(f"APP_CLIENT_DIR does not exist, is a symlink, or is not a directory: {client_dir}")
    index = client_dir / "index.html"
    if index.is_symlink() or not index.is_file():
        raise ValueError(f"APP_CLIENT_DIR must contain a non-symlink index.html: {client_dir}")
    for path in client_dir.rglob("*"):
        if path.is_symlink():
            raise ValueError(f"Symlinks are forbidden inside APP_CLIENT_DIR: {path}")
        if path.is_file() and path.suffix.lower() not in ALLOWED_CLIENT_EXTS:
            raise ValueError(f"Unsupported file type inside APP_CLIENT_DIR: {path.name}")
    return client_dir


class _ClientFiles(StaticFiles):
    async def get_response(self, path: str, scope: Any):
        method = scope.get("method", "GET")
        if method not in ("GET", "HEAD") or path == "api" or path.startswith("api/"):
            return JSONResponse(web.error_body("not_found", "Not found"), status_code=404)
        return await super().get_response(path, scope)


def _csp_sources(extra: tuple[str, ...], *, default_none: bool = False) -> str:
    if not extra:
        return "'none'" if default_none else "'self'"
    return " ".join(("'self'", *extra)) if not default_none else " ".join(extra)


def _csp_header(ed: registry.Edition) -> str:
    img_src = _csp_sources(ed.headers.img_src)
    font_src = _csp_sources(ed.headers.font_src)
    connect_src = _csp_sources(ed.headers.connect_src)
    frame_src = _csp_sources(ed.headers.frame_src, default_none=True)
    return (
        f"default-src 'self'; script-src 'self'; style-src 'self'; img-src {img_src}; "
        f"font-src {font_src}; connect-src {connect_src}; frame-src {frame_src}; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    )


def _permissions_policy(ed: registry.Edition) -> str:
    parts = [f"{feat}=(self)" for feat in ed.headers.allow_self]
    parts.append("geolocation=()")
    return ", ".join(parts)


class _BodyLimitCSRFAndHeadersMiddleware:
    """Pure ASGI middleware enforcing max_body_bytes, CSRF header, and universal security headers."""

    def __init__(self, app: Any, *, settings: Settings, csp: str, perm_policy: str) -> None:
        self.app = app
        self.settings = settings
        self.csp_bytes = csp.encode("latin-1")
        self.perm_bytes = perm_policy.encode("latin-1")
        self.csrf_expected = settings.csrf_header_value

    def _inject_headers(self, raw_headers: list[tuple[bytes, bytes]], path: str) -> list[tuple[bytes, bytes]]:
        existing = {k.lower() for k, _ in raw_headers}
        out = list(raw_headers)
        defaults: list[tuple[bytes, bytes]] = [
            (b"content-security-policy", self.csp_bytes),
            (b"x-content-type-options", b"nosniff"),
            (b"x-frame-options", b"DENY"),
            (b"referrer-policy", b"strict-origin-when-cross-origin"),
            (b"permissions-policy", self.perm_bytes),
        ]
        if self.settings.cookie_secure:
            defaults.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
        for k, v in defaults:
            if k not in existing:
                out.append((k, v))
        if path.startswith("/api/") or path == "/health/cleanup":
            out = [(k, v) for k, v in out if k.lower() != b"cache-control"]
            out.append((b"cache-control", b"no-store"))
        elif path != "/health" and b"cache-control" not in existing:
            out.append((b"cache-control", b"no-cache"))
        return out

    async def _send_json_error(self, send: Any, path: str, status: int, code: str, message: str) -> None:
        payload = json.dumps(web.error_body(code, message)).encode("utf-8")
        headers = self._inject_headers(
            [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode("ascii")),
            ],
            path,
        )
        await send({"type": "http.response.start", "status": status, "headers": headers})
        await send({"type": "http.response.body", "body": payload})

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        path: str = scope.get("path", "")
        method: str = scope.get("method", "GET").upper()
        req_headers = {k.lower(): v.decode("latin-1") for k, v in scope.get("headers", [])}

        if (
            path.startswith("/api/")
            and method not in ("GET", "HEAD", "OPTIONS")
            and req_headers.get(b"x-requested-with") != self.csrf_expected
        ):
            await self._send_json_error(send, path, 403, "missing_app_header", "Missing required CSRF header")
            return

        cl_raw = req_headers.get(b"content-length")
        if cl_raw is not None:
            if not cl_raw.strip().isdigit():
                await self._send_json_error(send, path, 400, "invalid_content_length", "Invalid Content-Length")
                return
            if int(cl_raw.strip()) > self.settings.max_body_bytes:
                await self._send_json_error(
                    send, path, 413, "payload_too_large", "Request body exceeds maximum allowed size"
                )
                return

        body_buf = bytearray()
        if method not in ("GET", "HEAD", "OPTIONS"):
            while True:
                msg = await receive()
                msg_type = msg.get("type")
                if msg_type == "http.disconnect":
                    return
                if msg_type == "http.request":
                    body_buf.extend(msg.get("body", b""))
                    if len(body_buf) > self.settings.max_body_bytes:
                        await self._send_json_error(
                            send, path, 413, "payload_too_large", "Request body exceeds maximum allowed size"
                        )
                        return
                    if not msg.get("more_body", False):
                        break

        replayed = False

        async def replay_receive() -> dict[str, Any]:
            nonlocal replayed
            if method in ("GET", "HEAD", "OPTIONS"):
                return await receive()
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body_buf), "more_body": False}
            return await receive()

        async def send_with_headers(message: dict[str, Any]) -> None:
            if message.get("type") == "http.response.start":
                headers = self._inject_headers(list(message.get("headers", [])), path)
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, replay_receive, send_with_headers)


def _clean_system_tables() -> list[dict]:
    with db.connect() as c:
        c.execute(
            """
            DELETE FROM sessions
            WHERE expires_at <= clock_timestamp()
               OR last_seen <= clock_timestamp() - make_interval(secs => %s::float8)
            """,
            (float(rules.SESSION_IDLE_SECONDS),),
        )
        c.execute("DELETE FROM export_tokens WHERE expires_at <= clock_timestamp()")
        c.execute(
            """
            DELETE FROM lockouts
            WHERE updated_at < clock_timestamp() - interval '1 day'
              AND (locked_until IS NULL OR locked_until <= clock_timestamp())
            """
        )
        c.execute("DELETE FROM rate_windows WHERE started_at < clock_timestamp() - interval '1 day'")
        tenants = c.execute("SELECT group_id FROM tenant_index").fetchall()
    return tenants


def _record_sweep(workspace_failures: int, system_failure: bool) -> None:
    failed = bool(workspace_failures or system_failure)
    if failed:
        # Never log identifiers, tenant data, SQL or exception messages from retention hooks.
        log.error("Cleanup failed: workspace_failures=%d system_failure=%s", workspace_failures, system_failure)
    with db.connect() as c:
        result = c.execute(
            """UPDATE cleanup_status SET
                   last_finished_at = statement_timestamp(),
                   last_success_at = CASE WHEN %s THEN last_success_at ELSE statement_timestamp() END,
                   last_workspace_failures = %s, last_system_failure = %s,
                   failed_sweeps = failed_sweeps + %s
               WHERE singleton""",
            (failed, workspace_failures, system_failure, int(failed)),
        )
        if result.rowcount != 1:
            raise RuntimeError("Missing cleanup summary")


def clean_up_once() -> None:
    """Serialize sweeps and publish their outcome before releasing the advisory lock."""
    with db.only_one_worker() as acquired:
        if not acquired:
            return
        failures = 0
        try:
            ed = registry.edition()
            keep_days = regions.active().activity_log_kept_days
            for row in _clean_system_tables():
                gid = row["group_id"]
                try:
                    with db.connect(gid) as tc:
                        trash_mod.purge_expired_trash(gid, conn=tc)
                        groups_db.purge_removed_members(gid, conn=tc)
                        tc.execute("SELECT public.prune_activity_log(%s, %s)", (gid, keep_days))
                        for hook in ed.retention:
                            hook(gid, tc)
                except Exception:
                    # Each workspace has its own transaction. Continue after a rollback.
                    failures += 1
        except Exception:
            _record_sweep(failures, system_failure=True)
        else:
            _record_sweep(failures, system_failure=False)


async def _cleanup_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(clean_up_once)
        except Exception:
            # Lock acquisition or summary persistence may fail while PostgreSQL is down.
            log.error("Cleanup worker failed outside the sweep. Check database and cleanup health.")
        await asyncio.sleep(CLEANUP_SECONDS)


def _cleanup_health() -> JSONResponse:
    try:
        with db.connect() as c:
            summary = c.execute(
                """SELECT last_finished_at, last_success_at, last_workspace_failures,
                          last_system_failure, failed_sweeps,
                          clock_timestamp() - COALESCE(last_success_at, created_at)
                              >= make_interval(secs => %s) AS overdue
                   FROM cleanup_status WHERE singleton""",
                (2 * CLEANUP_SECONDS,),
            ).fetchone()
    except Exception:
        summary = None
    if not summary:
        return JSONResponse({"status": "unavailable"}, status_code=503)
    if summary["overdue"]:
        status = "overdue"
    elif summary["last_system_failure"] or summary["last_workspace_failures"]:
        status = "degraded"
    elif not summary["last_success_at"]:
        status = "pending"
    else:
        status = "ok"
    for key in ("last_success_at", "last_finished_at"):
        if summary[key] is not None:
            summary[key] = summary[key].isoformat()
    return JSONResponse({"status": status, **summary}, status_code=200 if status == "ok" else 503)


def create_app(
    settings: Settings,
    edition: registry.Edition,
    *,
    skip_db_startup_check: bool = False,
) -> FastAPI:
    """Create and configure the FastAPI app for a single Edition and Region."""
    if settings.edition != edition.name:
        raise ValueError(f"Settings.edition ({settings.edition!r}) does not match edition ({edition.name!r})")

    active_region = regions.install(
        settings.region,
        extra_regions=edition.regions,
        lattice=edition.lattice,
    )
    backends = ai.default_backends(active_region, ed=edition)
    registry.install(edition, backends=backends, active_region=active_region)

    client_root = validate_client_dir(settings.client_dir) if settings.client_dir else None

    access_log = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, log_privacy.HideQueryStrings) for f in access_log.filters):
        access_log.addFilter(log_privacy.HideQueryStrings())

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        task: asyncio.Task[None] | None = None
        if not skip_db_startup_check:
            crypto._load_keys()
            db.check_safe_to_run()

            task = asyncio.create_task(_cleanup_loop())
        monitor = asyncio.create_task(readiness.monitor(runtime.service_url())) if ai.configured() else None
        try:
            yield
        finally:
            for worker in (monitor, task):
                if worker is not None:
                    worker.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await worker
            ai.close_http_client()
            db.close_pool()

    app = FastAPI(
        title=f"governed-core ({edition.name})",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.settings = settings

    csp = _csp_header(edition)
    perm_policy = _permissions_policy(edition)
    app.add_middleware(
        _BodyLimitCSRFAndHeadersMiddleware,
        settings=settings,
        csp=csp,
        perm_policy=perm_policy,
    )
    app.add_middleware(cookie_prefix.CookiePrefixes, enabled=settings.cookie_secure)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(settings.allowed_hosts))

    @app.exception_handler(web.ApiError)
    async def api_error(_request: Request, exc: web.ApiError):
        return JSONResponse(web.error_body(exc.code, exc.message), status_code=exc.status, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, _exc: RequestValidationError):
        return JSONResponse(web.error_body("invalid_input", "Request body or parameters are invalid"), status_code=422)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(_request: Request, exc: StarletteHTTPException):
        hdrs = dict(exc.headers) if exc.headers else None
        return JSONResponse(web.error_body("http_error", str(exc.detail)), status_code=exc.status_code, headers=hdrs)

    @app.exception_handler(Exception)
    async def unhandled_error(_request: Request, _exc: Exception):
        log.exception("Unhandled error")
        return JSONResponse(web.error_body("server_error", "Internal server error"), status_code=500)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    app.add_api_route("/health/cleanup", _cleanup_health, methods=["GET"])

    app.include_router(groups_routes.router, prefix=API_PREFIX)
    app.include_router(data_rights_routes.router, prefix=API_PREFIX)
    app.include_router(search_routes.router, prefix=API_PREFIX)
    app.include_router(ai.consents_router, prefix=API_PREFIX)
    for router in edition.routers:
        app.include_router(router, prefix=API_PREFIX)

    if client_root is not None:
        index_html = client_root / "index.html"

        @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
        def serve_index():
            return FileResponse(index_html, media_type="text/html")

        app.mount("/", _ClientFiles(directory=str(client_root)), name="client")

    return app

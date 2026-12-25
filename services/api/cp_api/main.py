"""FastAPI application factory."""

from __future__ import annotations

import importlib
import re
import time
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, Response
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from sqlalchemy import text
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import __version__
from .config import get_settings
from .core import new_correlation_id
from .db import dispose, session_scope
from .deps import close_redis, redis_client
from .errors import AppError
from .telemetry import HTTP_LATENCY, HTTP_REQUESTS, REGISTRY, configure, correlation_var, log

CID_RE = re.compile(r"^[A-Za-z0-9_.-]{8,64}$")
ROUTERS = ["auth", "account", "profile", "jobs", "sources", "studio", "applications", "mail", "automation", "interview",
           "gateway", "analytics", "assistant", "speech", "realtime"]


QUIET_ROUTES = frozenset({"/healthz", "/readyz", "/metrics"})  # polled every few seconds; they have metrics, not log lines


class RequestContext:
    """Pure ASGI middleware: correlation ID, security headers, body-size guard, request metrics and the request log."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: dict[str, Any], receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        s = get_settings()
        headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope.get("headers", [])}
        cid = headers.get("x-correlation-id", "")
        if not CID_RE.match(cid):
            cid = new_correlation_id()
        token = correlation_var.set(cid)
        started = time.perf_counter()
        status = {"code": 500}
        limit = (s.max_upload_mb + 2) * 1024 * 1024
        received = 0

        async def guarded_receive() -> dict[str, Any]:
            nonlocal received
            msg = await receive()
            if msg["type"] == "http.request":
                received += len(msg.get("body", b""))
                if received > limit:
                    raise AppError("request body is too large", code="too_large", status=413)
            return msg

        async def wrapped_send(message: dict[str, Any]) -> None:
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
                h = MutableHeaders(scope=message)
                h["X-Correlation-ID"] = cid
                h["X-Content-Type-Options"] = "nosniff"
                h["X-Frame-Options"] = "DENY"
                h["Referrer-Policy"] = "no-referrer"
                h["Permissions-Policy"] = "camera=(), geolocation=(), microphone=(self)"
                h["Cross-Origin-Resource-Policy"] = "same-site"
                if scope["path"].startswith("/api"):
                    h.setdefault("Cache-Control", "no-store")
                    h.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
                if s.cookie_secure:
                    h["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
            await send(message)

        try:
            if int(headers.get("content-length", "0") or 0) > limit:
                resp = JSONResponse({"error": {"code": "too_large", "message": "request body is too large",
                                               "correlation_id": cid}}, status_code=413)
                await resp(scope, receive, wrapped_send)
            else:
                await self.app(scope, guarded_receive, wrapped_send)
        finally:
            route = getattr(scope.get("route"), "path", None) or "unmatched"
            method = scope.get("method", "GET")
            elapsed = time.perf_counter() - started
            HTTP_REQUESTS.labels(method, route, str(status["code"])).inc()
            HTTP_LATENCY.labels(method, route).observe(elapsed)
            if route not in QUIET_ROUTES:
                # one line per request: the route template - never the path, the query string, a header or the body
                emit = log.error if status["code"] >= 500 else log.info
                emit("http.request", method=method, route=route, status=status["code"], duration_ms=round(elapsed * 1000, 1))
            correlation_var.reset(token)


def _problem(status: int, code: str, message: str, detail: Any = None) -> JSONResponse:
    body: dict[str, Any] = {"error": {"code": code, "message": message, "correlation_id": correlation_var.get()}}
    if detail is not None:
        body["error"]["detail"] = detail
    return JSONResponse(body, status_code=status)


@asynccontextmanager
async def lifespan(app: FastAPI):
    configure()
    s = get_settings()
    s.storage_dir.mkdir(parents=True, exist_ok=True)
    s.master_key_bytes()  # fail fast when the key is missing in production
    log.info("api.start", env=s.env, external_actions=s.external_actions, version=__version__)
    hooks = []
    for name in ("cp_api.domain.runtime",):
        try:
            mod = importlib.import_module(name)
        except ModuleNotFoundError:
            continue
        if hasattr(mod, "startup"):
            await mod.startup(app)
            hooks.append(mod)
    try:
        yield
    finally:
        for mod in hooks:
            if hasattr(mod, "shutdown"):
                await mod.shutdown(app)
        await close_redis()
        await dispose()
        # the last line of a clean stop: in-flight requests are finished, connections are closed. An operator (and
        # the deployment test) can tell a completed shutdown from a process that was killed.
        log.info("api.stop")


def create_app() -> FastAPI:
    s = get_settings()
    app = FastAPI(title="CareerPilot AI", version=__version__, lifespan=lifespan,
                  docs_url=None if s.is_prod else "/api/docs", redoc_url=None, openapi_url="/api/openapi.json")
    app.add_middleware(
        CORSMiddleware, allow_origins=[s.web_origin], allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=["content-type", "x-csrf-token", "authorization", "x-correlation-id", "idempotency-key"],
        expose_headers=["x-correlation-id", "content-disposition"],
    )
    app.add_middleware(RequestContext)

    @app.exception_handler(AppError)
    async def _app_error(_: Request, exc: AppError) -> JSONResponse:
        return _problem(exc.status, exc.code, exc.message, exc.detail)

    @app.exception_handler(RequestValidationError)
    async def _validation(_: Request, exc: RequestValidationError) -> JSONResponse:
        # field locations and messages only: submitted values are never echoed back
        fields = [{"field": ".".join(str(p) for p in e["loc"] if p != "body"), "message": e["msg"]}
                  for e in exc.errors()]
        return _problem(422, "validation_error", "the request is not valid", fields)

    @app.exception_handler(StarletteHTTPException)
    async def _http(_: Request, exc: StarletteHTTPException) -> JSONResponse:
        return _problem(exc.status_code, "http_error", str(exc.detail))

    @app.exception_handler(Exception)
    async def _unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.error("api.unhandled", error_type=type(exc).__name__, error=str(exc)[:300])
        return _problem(500, "internal_error", "an unexpected error occurred")

    @app.get("/healthz", include_in_schema=False)
    async def healthz() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @app.get("/readyz", include_in_schema=False)
    async def readyz() -> JSONResponse:
        checks: dict[str, str] = {}
        try:
            async with session_scope() as db:
                await db.execute(text("SELECT 1"))
                rev = (await db.execute(text("SELECT version_num FROM alembic_version"))).scalar_one_or_none()
            checks["database"] = "ok"
            checks["schema"] = rev or "missing"
        except Exception as e:  # noqa: BLE001
            checks["database"] = f"error:{type(e).__name__}"
        try:
            await redis_client().ping()
            checks["redis"] = "ok"
            # who delivers events and runs schedules: this process, or a worker that reported in recently
            beat = await redis_client().get("cp:worker:heartbeat")
            checks["worker"] = "inline" if s.inline_runtime else (str(beat).split("|", 1)[0] if beat else "not_seen")
        except Exception as e:  # noqa: BLE001
            checks["redis"] = f"error:{type(e).__name__}"
        ok = checks.get("database") == "ok" and checks.get("schema") not in (None, "missing")
        return JSONResponse({"status": "ready" if ok else "not_ready", "checks": checks},
                            status_code=200 if ok else 503)

    @app.get("/metrics", include_in_schema=False)
    async def metrics() -> Response:
        if not s.metrics_enabled:
            return Response(status_code=404)
        return Response(generate_latest(REGISTRY), media_type=CONTENT_TYPE_LATEST)

    for name in ROUTERS:
        try:
            mod = importlib.import_module(f"cp_api.routers.{name}")
        except ModuleNotFoundError as e:
            if e.name == f"cp_api.routers.{name}":
                continue
            raise
        app.include_router(mod.router, prefix="/api")
    return app


app = create_app()

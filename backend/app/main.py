"""FastAPI application factory and shared runtime state."""
from __future__ import annotations

import logging
import time
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import AsyncIterator

import asyncio

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse

from app.api.router import api_router
from app.config import ensure_directories, get_settings
from app.services import propagator as propagator_service
from app.services.anomaly import AnomalyDetector
from app.services.archive import create_archive
from app.services.auth import load_roles, load_tenants, resolve_role, resolve_tenant
from app.services.catalog import get_catalog
from app.services.conjunction import ConjunctionScreener
from app.services.entitlements import LicenseError, load_license
from app.services.events import EventHistory
from app.services.observability import AuditLog, Metrics
from app.services.store import Database

logger = logging.getLogger("sda")


def configure_logging() -> None:
    level = getattr(logging, get_settings().log_level, logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    configure_logging()
    settings = get_settings()
    ensure_directories(settings)
    catalog = get_catalog()
    snapshot = catalog.load()
    app.state.settings = settings
    app.state.catalog = catalog
    app.state.propagator = propagator_service
    app.state.screener = ConjunctionScreener(catalog)
    app.state.detector = AnomalyDetector(settings.history_dir)
    # Pre-parse the latest history snapshot so the first anomaly request does
    # not pay the cold-cache disk/JSON cost.
    app.state.detector.latest_snapshot()
    app.state.db = Database(settings.database_path)
    app.state.metrics = Metrics()
    app.state.audit = AuditLog(settings.audit_log_path)
    app.state.api_roles = load_roles(settings)
    app.state.api_tenants = load_tenants(settings)
    app.state.event_queues = set()
    app.state.event_history = EventHistory()
    app.state.event_loop = asyncio.get_running_loop()
    app.state.archive = create_archive(settings)
    try:
        app.state.license = load_license(settings.signing_secret, settings.license)
    except LicenseError as exc:
        logger.warning("Licence rejected: %s", exc)
        app.state.license = None
    app.state.started_at = time.time()
    app.state.started_iso = datetime.now(timezone.utc).isoformat()
    app.state.last_screening = None
    app.state.last_screening_id = None
    app.state.last_anomalies = None
    logger.info(
        "SDA ready: %d catalogue objects (%s) in %s mode",
        len(snapshot.entries),
        ", ".join(f"{k}={v}" for k, v in snapshot.sources.items()),
        settings.environment,
    )
    yield
    app.state.db.close()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        description=(
            "Air-gapped Space Domain Awareness and orbital conjunction screening "
            "service. SGP4 propagation, KD-tree conjunction screening, maneuver "
            "detection and CDM export."
        ),
        docs_url="/docs" if settings.enable_docs else None,
        redoc_url=None,
        openapi_url="/openapi.json" if settings.enable_docs else None,
        lifespan=lifespan,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    rate_buckets: dict[str, list[float]] = defaultdict(list)

    def _rate_limited(key: str, limit: int) -> bool:
        now = time.monotonic()
        bucket = [stamp for stamp in rate_buckets[key] if now - stamp < 60.0]
        rate_buckets[key] = bucket
        if len(bucket) >= limit:
            return True
        bucket.append(now)
        return False

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("x-request-id", uuid.uuid4().hex[:12])
        request.state.request_id = request_id
        traceparent = request.headers.get("traceparent", "")
        parts = traceparent.split("-")
        trace_id = parts[1] if len(parts) >= 2 and len(parts[1]) == 32 else uuid.uuid4().hex
        request.state.trace_id = trace_id
        path = request.url.path

        if settings.auth_enabled and path.startswith("/api") and path != "/api/health":
            provided = request.headers.get("x-api-key", "")
            role = resolve_role(provided, app.state.api_roles)
            if role is None:
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Invalid or missing API key", "request_id": request_id},
                )
            request.state.api_role = role
            request.state.tenant = resolve_tenant(provided, app.state.api_tenants)
            if request.state.tenant:
                app.state.metrics.observe_tenant(request.state.tenant)
                if (
                    settings.tenant_rate_limit_per_minute > 0
                    and path.startswith("/api")
                    and _rate_limited(f"tenant:{request.state.tenant}", settings.tenant_rate_limit_per_minute)
                ):
                    return JSONResponse(
                        status_code=429,
                        content={
                            "detail": "Tenant rate limit exceeded",
                            "request_id": request_id,
                        },
                        headers={"Retry-After": "60"},
                    )

        if settings.rate_limit_per_minute > 0 and path.startswith("/api"):
            client = request.client.host if request.client else "unknown"
            if _rate_limited(client, settings.rate_limit_per_minute):
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded", "request_id": request_id},
                    headers={"Retry-After": "60"},
                )

        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("Unhandled error [%s] %s %s", request_id, request.method, path)
            app.state.metrics.observe(path, (time.perf_counter() - started) * 1000.0, 500)
            return JSONResponse(
                status_code=500,
                content={
                    "detail": "Internal server error",
                    "request_id": request_id,
                },
            )
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        response.headers["x-request-id"] = request_id
        response.headers["x-trace-id"] = trace_id
        response.headers["x-response-time-ms"] = f"{elapsed_ms:.2f}"
        cache_hit = getattr(request.state, "cache_hit", None)
        if cache_hit is not None:
            response.headers["x-screen-cache"] = "hit" if cache_hit else "miss"
        app.state.metrics.observe(path, elapsed_ms, response.status_code)
        if elapsed_ms > 2000:
            logger.warning("Slow request [%s] %s %s %.0f ms", request_id, request.method, path, elapsed_ms)
        return response

    app.include_router(api_router)

    @app.get("/status", include_in_schema=False)
    def status_page() -> HTMLResponse:
        return HTMLResponse(
            """<!doctype html>
<html lang=\"en\"><head><meta charset=\"utf-8\">\
<meta http-equiv=\"refresh\" content=\"15\">\
<title>SDA Status</title>
<style>body{font-family:system-ui,sans-serif;background:#0f172a;color:#e2e8f0;
max-width:760px;margin:40px auto;padding:0 16px}h1{font-size:20px}
pre{background:#1e293b;padding:16px;border-radius:8px;overflow:auto}</style>
</head><body><h1>SDA Operational Status</h1>
<p>Auto-refreshes every 15 seconds.</p><pre id=\"s\">Loading…</pre>
<script>
fetch('/api/status').then(r=>r.json()).then(d=>{
  document.getElementById('s').textContent=JSON.stringify(d,null,2);
}).catch(e=>{document.getElementById('s').textContent='unavailable: '+e;});
</script></body></html>"""
        )

    return app


app = create_app()
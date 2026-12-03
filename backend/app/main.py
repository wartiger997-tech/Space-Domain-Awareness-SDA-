"""FastAPI application factory and shared runtime state."""
from __future__ import annotations

import hmac
import logging
import time
import uuid
from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import AsyncIterator

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.router import api_router
from app.config import ensure_directories, get_settings
from app.services import propagator as propagator_service
from app.services.anomaly import AnomalyDetector
from app.services.catalog import get_catalog
from app.services.conjunction import ConjunctionScreener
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
    app.state.db = Database(settings.database_path)
    app.state.metrics = Metrics()
    app.state.audit = AuditLog(settings.audit_log_path)
    app.state.started_at = time.time()
    app.state.started_iso = datetime.now(timezone.utc).isoformat()
    app.state.last_screening = None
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

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("x-request-id", uuid.uuid4().hex[:12])
        request.state.request_id = request_id
        path = request.url.path

        if settings.auth_enabled and path.startswith("/api") and path != "/api/health":
            provided = request.headers.get("x-api-key", "")
            if not hmac.compare_digest(provided, settings.api_key):
                return JSONResponse(
                    status_code=401,
                    content={"detail": "Invalid or missing API key", "request_id": request_id},
                )

        if settings.rate_limit_per_minute > 0 and path.startswith("/api"):
            client = request.client.host if request.client else "unknown"
            now = time.monotonic()
            bucket = [stamp for stamp in rate_buckets[client] if now - stamp < 60.0]
            if len(bucket) >= settings.rate_limit_per_minute:
                rate_buckets[client] = bucket
                return JSONResponse(
                    status_code=429,
                    content={"detail": "Rate limit exceeded", "request_id": request_id},
                    headers={"Retry-After": "60"},
                )
            bucket.append(now)
            rate_buckets[client] = bucket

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
        response.headers["x-response-time-ms"] = f"{elapsed_ms:.2f}"
        app.state.metrics.observe(path, elapsed_ms, response.status_code)
        if elapsed_ms > 2000:
            logger.warning("Slow request [%s] %s %s %.0f ms", request_id, request.method, path, elapsed_ms)
        return response

    app.include_router(api_router)
    return app


app = create_app()
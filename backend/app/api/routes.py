"""HTTP routes for catalogue, propagation, screening, anomalies and reports."""
from __future__ import annotations

import csv
import io
import json
import zipfile
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import Response, StreamingResponse

from app.models.schemas import (
    AnomalyRequest,
    AnomalyResponse,
    CatalogPage,
    CatalogSummary,
    Conjunction,
    ConjunctionRequest,
    ConjunctionResponse,
    HealthResponse,
    OrbitRegime,
    PropagationResponse,
    PropagateRequest,
    Watchlist,
    WatchlistCreate,
    WatchlistSummary,
)
from app.services.anomaly import diff_catalog
from app.services.auth import ROLE_ADMIN, ROLE_OPERATOR, role_at_least
from app.services.catalog import SourceGroup, parse_cache_stats
from app.services.conjunction import summarize
from app.services.events import publish, subscribe, unsubscribe
from app.services.propagator import propagation_cache_stats
from app.services.reports import cdm_json, render_pdf
from app.services.signing import manifest_entry, sign_bytes

def require_role(minimum: str):
    """Route dependency enforcing a minimum role (no-op when auth is off)."""

    def _dependency(request: Request) -> None:
        role = getattr(request.state, "api_role", None)
        if role is not None and not role_at_least(role, minimum):
            raise HTTPException(status_code=403, detail=f"Role '{minimum}' required")

    return _dependency


def _enforce_write_role(request: Request) -> None:
    if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
        require_role(ROLE_OPERATOR)(request)


router = APIRouter(tags=["sda"], dependencies=[Depends(_enforce_write_role)])


def _entitlement_limit(state: Any) -> int | None:
    licence = getattr(state, "license", None)
    return int(licence.max_objects) if licence is not None else None


def _check_entitlement(state: Any, requested: int, request: Request | None = None) -> None:
    limit = _entitlement_limit(state)
    if limit and requested > limit:
        raise HTTPException(
            status_code=403,
            detail=f"Licence allows at most {limit} objects per request (requested {requested})",
        )
    tenant_limit = int(getattr(state.settings, "tenant_max_objects", 0) or 0)
    tenant = getattr(getattr(request, "state", None), "tenant", None) if request else None
    if tenant and tenant_limit and requested > tenant_limit:
        raise HTTPException(
            status_code=403,
            detail=f"Tenant '{tenant}' allows at most {tenant_limit} objects per request",
        )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime | None) -> datetime:
    if value is None:
        return _now()
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def _run_screening(
    request: Request, body: ConjunctionRequest
) -> ConjunctionResponse:
    """Shared screening path used by the direct and watchlist endpoints."""
    state = request.app.state
    body = body.model_copy(update={"start": _as_utc(body.start)})
    requested = len(body.primary_ids) + len(body.secondary_ids)
    _check_entitlement(state, requested, request)
    try:
        conjunctions = state.screener.screen(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    response = ConjunctionResponse(
        generated_at=_now(), request=body, count=len(conjunctions), conjunctions=conjunctions
    )
    state.last_screening = response
    screening_id = state.db.save_screening(response)
    state.last_screening_id = screening_id
    state.metrics.increment("screenings")
    state.metrics.increment("conjunctions", len(conjunctions))
    state.metrics.increment("screen_cache_hits" if state.screener.last_cache_hit else "screen_cache_misses")
    state.audit.log(
        "screening",
        request.state.request_id,
        screening_id=screening_id,
        count=len(conjunctions),
        duration_hours=body.duration_hours,
        cache_hit=state.screener.last_cache_hit,
    )
    request.state.cache_hit = state.screener.last_cache_hit
    publish(
        state,
        "screening",
        {
            "screening_id": screening_id,
            "count": len(conjunctions),
            "generated_at": response.generated_at.isoformat(),
            "risk": summarize(conjunctions),
        },
    )
    return response


@router.get("/health", response_model=HealthResponse, summary="Liveness and catalogue status")
def health(request: Request) -> HealthResponse:
    state = request.app.state
    snap = state.catalog.snapshot
    return HealthResponse(
        status="ok",
        version="1.0.0",
        environment=state.settings.environment,
        air_gapped=state.settings.is_air_gapped,
        catalog_objects=len(snap.entries),
        uptime_seconds=round(__import__("time").time() - state.started_at, 3),
    )


@router.get("/catalog/summary", response_model=CatalogSummary, summary="Catalogue statistics")
def catalog_summary(request: Request) -> CatalogSummary:
    snap = request.app.state.catalog.snapshot
    return CatalogSummary(
        total_objects=len(snap.entries),
        sources=snap.sources,
        fetched_at=snap.fetched_at,
        index={
            "fingerprint": request.app.state.catalog.fingerprint()[:16],
            "data_dir": str(request.app.state.settings.data_dir),
            "history_snapshots": len(list(request.app.state.settings.history_dir.glob("snapshot_*.json"))),
        },
        regimes=request.app.state.catalog.regimes(),
    )


@router.get("/catalog", response_model=CatalogPage, summary="Search and page the catalogue")
def catalog(
    request: Request,
    search: str | None = Query(None, max_length=64),
    source: SourceGroup | None = Query(None),
    regime: OrbitRegime | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
) -> CatalogPage:
    total, items = request.app.state.catalog.filter(
        search=search, source=source, regime=regime, limit=page_size, offset=(page - 1) * page_size
    )
    return CatalogPage(total=total, page=page, page_size=page_size, items=items)


@router.get("/catalog/diff", summary="Diff the catalogue against a historical snapshot")
def catalog_diff(
    request: Request,
    baseline: datetime | None = Query(None, description="Snapshot timestamp (defaults to latest)"),
) -> dict[str, Any]:
    state = request.app.state
    snapshot = state.detector.latest_snapshot(before=_as_utc(baseline))
    if snapshot is None:
        raise HTTPException(status_code=404, detail="No historical snapshot available for comparison")
    return {
        "generated_at": _now().isoformat(),
        "baseline": snapshot.timestamp.isoformat(),
        "baseline_path": str(snapshot.path),
        **diff_catalog(state.catalog.snapshot.entries, list(snapshot.entries.values())),
    }


@router.get("/catalog/quality", summary="Catalogue freshness and data-confidence report")
def catalog_quality(
    request: Request,
    max_age_days: int | None = Query(None, ge=1, le=3650),
) -> dict[str, Any]:
    return request.app.state.catalog.quality_report(max_age_days)


@router.get("/catalog/{norad_id}", summary="Fetch one catalogue entry")
def catalog_entry(request: Request, norad_id: int) -> dict[str, Any]:
    entry = request.app.state.catalog.get(norad_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"NORAD {norad_id} not found in cached catalogue")
    return entry.model_dump(mode="json")


@router.post("/propagate", response_model=PropagationResponse, summary="Propagate objects with SGP4")
def propagate(request: Request, body: PropagateRequest) -> PropagationResponse:
    state = request.app.state
    _check_entitlement(state, len(body.norad_ids), request)
    entries = state.catalog.get_many(body.norad_ids)
    missing = sorted(set(body.norad_ids) - {e.norad_id for e in entries})
    if missing:
        raise HTTPException(status_code=404, detail=f"Unknown NORAD IDs: {missing}")
    start = _as_utc(body.start)
    try:
        result = state.propagator.propagate_entries(
            entries, start, body.duration_hours, body.step_seconds, body.frame
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    objects = [
        {
            "norad_id": e.norad_id,
            "name": e.name,
            "source": e.source,
            "epoch": e.epoch.isoformat(),
        }
        for e in entries
    ]
    samples = result.positions.tolist()
    return PropagationResponse(
        start=start,
        end=result.end,
        step_seconds=body.step_seconds,
        frame=body.frame,
        times=[t.isoformat() for t in result.times],
        objects=objects,
        samples=samples,
    )


@router.post(
    "/conjunctions/screen",
    response_model=ConjunctionResponse,
    summary="Screen for conjunctions using a KD-tree",
)
def screen_conjunctions(request: Request, body: ConjunctionRequest) -> ConjunctionResponse:
    return _run_screening(request, body)


@router.get(
    "/conjunctions/latest",
    response_model=ConjunctionResponse,
    summary="Most recent screening result held in memory",
)
def latest_conjunctions(request: Request) -> ConjunctionResponse:
    latest = request.app.state.last_screening
    if latest is None:
        raise HTTPException(status_code=404, detail="No screening has been run yet")
    return latest


@router.get("/conjunctions/summary", summary="Risk summary of the latest screening")
def conjunction_summary(request: Request) -> dict[str, Any]:
    latest = request.app.state.last_screening
    conjunctions = latest.conjunctions if latest else []
    counts = summarize(conjunctions)
    red = [c for c in conjunctions if c.risk_level == "red"]
    next_event = min(conjunctions, key=lambda c: c.tca) if conjunctions else None
    return {
        "generated_at": _now().isoformat(),
        "screening_count": len(conjunctions),
        "by_risk": counts,
        "red_count": len(red),
        "next_tca": next_event.tca.isoformat() if next_event else None,
        "next_miss_km": next_event.miss_distance_km if next_event else None,
        "highest_risk": max(conjunctions, key=lambda c: c.risk_score).conjunction_id
        if conjunctions
        else None,
    }


@router.get("/conjunctions/export.csv", summary="Export the latest screening as CSV")
def export_conjunctions_csv(
    request: Request,
    screening_id: int | None = Query(None),
) -> Response:
    state = request.app.state
    conjunctions = None
    if screening_id is not None:
        stored = state.db.get_screening(screening_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="Screening not found")
        conjunctions = stored["conjunctions"]
    else:
        latest = state.last_screening
        conjunctions = latest.conjunctions if latest else []
    buffer = io.StringIO()
    writer = csv.writer(buffer)
    writer.writerow(
        [
            "conjunction_id",
            "tca_utc",
            "primary_norad_id",
            "primary_name",
            "secondary_norad_id",
            "secondary_name",
            "miss_distance_km",
            "relative_velocity_km_s",
            "probability_of_collision",
            "risk_level",
            "risk_score",
        ]
    )
    for item in conjunctions:
        data = item if isinstance(item, dict) else item.model_dump(mode="json")
        writer.writerow(
            [
                data.get("conjunction_id"),
                data.get("tca"),
                data.get("primary_norad_id"),
                data.get("primary_name"),
                data.get("secondary_norad_id"),
                data.get("secondary_name"),
                data.get("miss_distance_km"),
                data.get("relative_velocity_km_s"),
                data.get("probability_of_collision"),
                data.get("risk_level"),
                data.get("risk_score"),
            ]
        )
    state.metrics.increment("csv_exports")
    state.audit.log("csv_export", request.state.request_id, rows=len(conjunctions))
    return Response(
        content=buffer.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="conjunctions.csv"'},
    )


@router.post(
    "/anomalies/detect",
    response_model=AnomalyResponse,
    summary="Detect maneuvers from TLE deltas",
)
def detect_anomalies(
    request: Request, body: AnomalyRequest | None = None
) -> AnomalyResponse:
    state = request.app.state
    compared, anomalies = state.detector.detect(
        state.catalog.snapshot.entries, thresholds=body
    )
    response = AnomalyResponse(generated_at=_now(), compared_objects=compared, anomalies=anomalies)
    state.last_anomalies = response
    anomaly_id = state.db.save_anomalies(response)
    state.metrics.increment("anomaly_scans")
    state.metrics.increment("anomalies", len(anomalies))
    state.audit.log(
        "anomaly_scan",
        request.state.request_id,
        anomaly_id=anomaly_id,
        compared=compared,
        anomalies=len(anomalies),
    )
    publish(
        state,
        "anomaly_scan",
        {
            "anomaly_id": anomaly_id,
            "compared": compared,
            "anomalies": len(anomalies),
            "generated_at": response.generated_at.isoformat(),
        },
    )
    return response


@router.get("/anomalies/latest", response_model=AnomalyResponse, summary="Most recent anomaly result")
def latest_anomalies(request: Request) -> AnomalyResponse:
    latest = request.app.state.last_anomalies
    if latest is None:
        raise HTTPException(status_code=404, detail="No anomaly scan has been run yet")
    return latest


@router.get("/summary", summary="Dashboard aggregate")
def dashboard_summary(request: Request) -> dict[str, Any]:
    state = request.app.state
    latest = state.last_screening
    conjunctions = latest.conjunctions if latest else []
    counts = summarize(conjunctions)
    next_event = min(conjunctions, key=lambda c: c.tca) if conjunctions else None
    anomalies = state.last_anomalies.anomalies if state.last_anomalies else []
    return {
        "generated_at": _now().isoformat(),
        "catalogue": {
            "total": len(state.catalog.snapshot.entries),
            "sources": state.catalog.snapshot.sources,
            "fetched_at": state.catalog.snapshot.fetched_at.isoformat()
            if state.catalog.snapshot.fetched_at
            else None,
        },
        "conjunctions": {
            "count": len(conjunctions),
            "by_risk": counts,
            "next_tca": next_event.tca.isoformat() if next_event else None,
            "next_miss_km": next_event.miss_distance_km if next_event else None,
        },
        "anomalies": {
            "count": len(anomalies),
            "by_severity": {
                level: sum(1 for a in anomalies if a.severity == level)
                for level in ("green", "amber", "red")
            },
        },
    }


@router.get("/reports/cdm/{conjunction_id}", summary="Export a conjunction as CDM JSON or PDF")
def export_cdm(
    request: Request,
    conjunction_id: str,
    format: str = Query("json", pattern="^(json|pdf)$"),
    sign: bool = Query(False, description="Attach an HMAC-SHA256 signature header"),
) -> Response:
    state = request.app.state
    latest = state.last_screening
    match = None
    if latest is not None:
        match = next((c for c in latest.conjunctions if c.conjunction_id == conjunction_id), None)
    if match is None:
        match = state.db.get_conjunction(conjunction_id)
    if match is None:
        raise HTTPException(status_code=404, detail=f"Conjunction {conjunction_id} not found")
    if format == "pdf":
        content = render_pdf(match)
        media_type = "application/pdf"
    else:
        content = cdm_json(match)
        media_type = "application/json"
    state.db.save_report(conjunction_id, format, content)
    state.archive.store(f"{conjunction_id}.{format}", content)
    state.metrics.increment("report_exports")
    state.audit.log(
        "report_export",
        request.state.request_id,
        conjunction_id=conjunction_id,
        format=format,
        bytes=len(content),
    )
    headers = {"Content-Disposition": f'attachment; filename="{conjunction_id}.{format}"'}
    secret = getattr(state.settings, "signing_secret", "")
    if sign and secret:
        headers["x-cdm-signature"] = sign_bytes(secret, content)
        state.metrics.increment("signed_exports")
    return Response(
        content=content,
        media_type=media_type,
        headers=headers,
    )


@router.get("/reports/batch", summary="Export a screening as a ZIP of CDM files")
def export_batch(
    request: Request,
    screening_id: int | None = Query(None),
    format: str = Query("pdf", pattern="^(json|pdf)$"),
    limit: int = Query(200, ge=1, le=500),
) -> Response:
    state = request.app.state
    conjunctions: list[dict[str, Any]]
    if screening_id is not None:
        stored = state.db.get_screening(screening_id)
        if stored is None:
            raise HTTPException(status_code=404, detail="Screening not found")
        conjunctions = stored["conjunctions"]
    else:
        latest = state.last_screening
        conjunctions = [item.model_dump(mode="json") for item in latest.conjunctions] if latest else []
    conjunctions = conjunctions[:limit]
    if not conjunctions:
        raise HTTPException(status_code=404, detail="No conjunctions available for export")
    buffer = io.BytesIO()
    secret = getattr(state.settings, "signing_secret", "")
    manifest: list[dict[str, str]] = []
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for item in conjunctions:
            conjunction = Conjunction.model_validate(item)
            content = render_pdf(conjunction) if format == "pdf" else cdm_json(conjunction)
            name = f"{conjunction.conjunction_id}.{format}"
            archive.writestr(name, content)
            if secret:
                manifest.append(manifest_entry(name, content, secret))
        if secret:
            archive.writestr(
                "manifest.json",
                json.dumps(
                    {
                        "algorithm": "HMAC-SHA256",
                        "screening_id": screening_id,
                        "generated_at": _now().isoformat(),
                        "files": manifest,
                    },
                    indent=2,
                ).encode("utf-8"),
            )
    payload = buffer.getvalue()
    state.archive.store(f"screening-{screening_id or 'latest'}-cdm-batch.zip", payload)
    state.metrics.increment("batch_exports")
    if secret:
        state.metrics.increment("signed_exports")
    state.audit.log(
        "batch_export",
        request.state.request_id,
        screening_id=screening_id,
        format=format,
        count=len(conjunctions),
        bytes=len(payload),
    )
    return Response(
        content=payload,
        media_type="application/zip",
        headers={"Content-Disposition": 'attachment; filename="cdm-batch.zip"'},
    )


@router.get("/license", summary="Report the active offline entitlement")
def license_status(request: Request) -> dict[str, Any]:
    licence = getattr(request.app.state, "license", None)
    if licence is None:
        return {"licensed": False}
    return {
        "licensed": True,
        **licence.to_dict(),
        "days_left": licence.days_left(),
    }


@router.get("/status", summary="Operational status for dashboards and probes")
def status(request: Request) -> dict[str, Any]:
    state = request.app.state
    quality = state.catalog.quality_report()
    cache = state.screener.cache.stats()
    licence = getattr(state, "license", None)
    latest = state.last_screening
    return {
        "status": "ok" if quality["stale_percent"] < 50.0 else "degraded",
        "generated_at": _now().isoformat(),
        "uptime_seconds": state.metrics.snapshot()["uptime_seconds"],
        "catalogue": {
            "objects": quality["total"],
            "fingerprint": quality["fingerprint"],
            "fetched_at": quality["fetched_at"],
            "stale_percent": quality["stale_percent"],
        },
        "screening": {
            "last_screening_id": getattr(state, "last_screening_id", None),
            "count": len(latest.conjunctions) if latest else 0,
            "cache_hit_rate": cache["hit_rate"],
        },
        "entitlement": {"licensed": licence is not None, "days_left": licence.days_left() if licence else None},
        "archive": state.archive.stats(),
        "events": state.event_history.stats(),
    }


@router.get("/tenants", summary="Tenant key and request accounting")
def tenants(request: Request) -> dict[str, Any]:
    state = request.app.state
    snapshot = state.metrics.snapshot()
    configured = {tenant: 0 for tenant in state.api_tenants.values()}
    return {
        "configured": configured,
        "requests": snapshot.get("tenants", {}),
        "max_objects_per_request": state.settings.tenant_max_objects,
    }


@router.get("/reports/archive", summary="List archived report files")
def archive_list(request: Request, limit: int = Query(50, ge=1, le=500)) -> dict[str, Any]:
    return {"items": request.app.state.archive.list(limit)}


@router.get("/reports/archive/{name}", summary="Download an archived report file")
def archive_download(request: Request, name: str) -> Response:
    content = request.app.state.archive.get(name)
    if content is None:
        raise HTTPException(status_code=404, detail=f"Archive file {name} not found")
    media_type = "application/zip" if name.endswith(".zip") else "application/octet-stream"
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{Path(name).name}"'},
    )


@router.get("/whoami", summary="Report the caller's role")
def whoami(request: Request) -> dict[str, Any]:
    role = getattr(request.state, "api_role", None)
    return {
        "auth_enabled": request.app.state.settings.auth_enabled,
        "authenticated": role is not None,
        "role": role,
    }


@router.get("/events/stream", summary="Server-sent events for live screening updates")
async def event_stream(request: Request) -> StreamingResponse:
    state = request.app.state
    raw_last = request.headers.get("last-event-id") or request.query_params.get("last_event_id") or "0"
    try:
        last_id = int(raw_last)
    except ValueError:
        last_id = 0
    queue, replay = subscribe(state, last_id)

    async def _generator():
        for item in replay:
            yield f"id: {item['id']}\nevent: {item['event']}\ndata: {json.dumps(item['data'])}\n\n"
        if not replay:
            yield "event: ready\ndata: {\"status\": \"ok\"}\n\n"
        try:
            while True:
                if await request.is_disconnected():
                    break
                try:
                    payload = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                yield (
                    f"id: {payload.get('id', '')}\n"
                    f"event: {payload['event']}\n"
                    f"data: {json.dumps(payload['data'])}\n\n"
                )
        finally:
            unsubscribe(state, queue)

    return StreamingResponse(
        _generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/history/screenings", summary="List persisted screening runs")
def list_screenings(request: Request, limit: int = Query(20, ge=1, le=200)) -> dict[str, Any]:
    return {"items": request.app.state.db.list_screenings(limit)}


@router.get("/history/screenings/{screening_id}", summary="Fetch one persisted screening")
def get_screening(request: Request, screening_id: int) -> dict[str, Any]:
    item = request.app.state.db.get_screening(screening_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Screening not found")
    return item


@router.get("/history/conjunctions", summary="List persisted conjunctions")
def list_conjunctions(request: Request, limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    return {"items": request.app.state.db.list_conjunctions(limit)}


@router.get("/history/anomalies", summary="List persisted anomaly scans")
def list_anomaly_history(request: Request, limit: int = Query(20, ge=1, le=200)) -> dict[str, Any]:
    return {"items": request.app.state.db.list_anomalies(limit)}


@router.get("/history/compare", summary="Compare two persisted screenings")
def compare_screenings(
    request: Request,
    baseline_id: int | None = Query(None),
    current_id: int | None = Query(None),
    limit: int = Query(50, ge=1, le=500),
) -> dict[str, Any]:
    state = request.app.state
    if current_id is None:
        current_id = state.last_screening_id
    if current_id is None:
        raise HTTPException(status_code=404, detail="No screening has been run yet")
    if baseline_id is None:
        baseline_id = next(
            (item["id"] for item in state.db.list_screenings(50) if item["id"] != current_id),
            None,
        )
    if baseline_id is None:
        raise HTTPException(status_code=400, detail="No baseline screening available")
    baseline = state.db.get_screening(baseline_id)
    current = state.db.get_screening(current_id)
    if baseline is None or current is None:
        raise HTTPException(status_code=404, detail="Screening not found")

    def _key(item: dict[str, Any]) -> tuple[int, int]:
        return (item.get("primary_norad_id"), item.get("secondary_norad_id"))

    base_map = {_key(item): item for item in baseline["conjunctions"]}
    current_map = {_key(item): item for item in current["conjunctions"]}
    new_items = [current_map[k] for k in current_map if k not in base_map]
    resolved_items = [base_map[k] for k in base_map if k not in current_map]
    worsened: list[dict[str, Any]] = []
    improved: list[dict[str, Any]] = []
    unchanged = 0
    for key in set(base_map) & set(current_map):
        before, after = base_map[key], current_map[key]
        delta = float(after.get("risk_score", 0.0)) - float(before.get("risk_score", 0.0))
        if delta > 5.0:
            worsened.append({**after, "previous_risk_score": before.get("risk_score"), "delta": round(delta, 2)})
        elif delta < -5.0:
            improved.append({**after, "previous_risk_score": before.get("risk_score"), "delta": round(delta, 2)})
        else:
            unchanged += 1
    worsened.sort(key=lambda item: item["delta"], reverse=True)
    improved.sort(key=lambda item: item["delta"])
    return {
        "generated_at": _now().isoformat(),
        "baseline_id": baseline_id,
        "current_id": current_id,
        "baseline_generated_at": baseline["generated_at"],
        "current_generated_at": current["generated_at"],
        "summary": {
            "baseline_count": len(base_map),
            "current_count": len(current_map),
            "new": len(new_items),
            "resolved": len(resolved_items),
            "worsened": len(worsened),
            "improved": len(improved),
            "unchanged": unchanged,
        },
        "new": new_items[:limit],
        "resolved": resolved_items[:limit],
        "worsened": worsened[:limit],
        "improved": improved[:limit],
    }


# ----------------------------------------------------------------------
# Watchlists
# ----------------------------------------------------------------------
@router.get("/watchlists", summary="List operator watchlists")
def list_watchlists(request: Request, limit: int = Query(100, ge=1, le=500)) -> dict[str, Any]:
    items = request.app.state.db.list_watchlists(limit)
    summaries = [
        WatchlistSummary(
            id=item["id"],
            name=item["name"],
            primary_count=len(item["primary_ids"]),
            secondary_count=len(item["secondary_ids"]),
            created_at=datetime.fromisoformat(item["created_at"]),
        )
        for item in items
    ]
    return {"items": [item.model_dump(mode="json") for item in summaries], "total": len(summaries)}


@router.post("/watchlists", response_model=Watchlist, status_code=201, summary="Create a watchlist")
def create_watchlist(request: Request, body: WatchlistCreate) -> Watchlist:
    state = request.app.state
    if state.db.count_watchlists() >= state.settings.max_watchlists:
        raise HTTPException(status_code=409, detail="Watchlist capacity reached")
    watchlist_id = state.db.save_watchlist(body.model_dump())
    if watchlist_id is None:
        raise HTTPException(status_code=503, detail="Persistence is disabled; watchlists are unavailable")
    state.metrics.increment("watchlists_created")
    state.audit.log("watchlist_create", request.state.request_id, watchlist_id=watchlist_id)
    stored = state.db.get_watchlist(watchlist_id)
    return Watchlist.model_validate(stored)


@router.get("/watchlists/{watchlist_id}", response_model=Watchlist, summary="Fetch a watchlist")
def get_watchlist(request: Request, watchlist_id: int) -> Watchlist:
    stored = request.app.state.db.get_watchlist(watchlist_id)
    if stored is None:
        raise HTTPException(status_code=404, detail="Watchlist not found")
    return Watchlist.model_validate(stored)


@router.delete("/watchlists/{watchlist_id}", status_code=204, summary="Delete a watchlist")
def delete_watchlist(request: Request, watchlist_id: int) -> Response:
    if not request.app.state.db.delete_watchlist(watchlist_id):
        raise HTTPException(status_code=404, detail="Watchlist not found")
    request.app.state.audit.log(
        "watchlist_delete", request.state.request_id, watchlist_id=watchlist_id
    )
    return Response(status_code=204)


@router.post(
    "/watchlists/{watchlist_id}/screen",
    response_model=ConjunctionResponse,
    summary="Run a screening from a stored watchlist",
)
def screen_watchlist(request: Request, watchlist_id: int) -> ConjunctionResponse:
    stored = request.app.state.db.get_watchlist(watchlist_id)
    if stored is None:
        raise HTTPException(status_code=404, detail="Watchlist not found")
    body = ConjunctionRequest(
        primary_ids=stored["primary_ids"],
        secondary_ids=stored["secondary_ids"],
        secondary_group=stored["secondary_group"],
        duration_hours=stored["duration_hours"],
        coarse_step_seconds=stored["coarse_step_seconds"],
        fine_step_seconds=stored["fine_step_seconds"],
        miss_threshold_km=stored["miss_threshold_km"],
        max_results=stored["max_results"],
    )
    return _run_screening(request, body)


# ----------------------------------------------------------------------
# Metrics / cache
# ----------------------------------------------------------------------
@router.get("/audit", summary="Tail the JSONL audit log")
def audit_tail(
    request: Request,
    limit: int = Query(50, ge=1, le=500),
    event: str | None = Query(None, max_length=64),
) -> dict[str, Any]:
    state = request.app.state
    path = state.settings.audit_log_path
    if not path.name:
        return {"enabled": False, "items": []}
    recent: deque[dict[str, Any]] = deque(maxlen=max(limit * 20, 1000))
    try:
        with path.open("r", encoding="utf-8", errors="replace") as handle:
            for line in handle:
                try:
                    record = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if event and record.get("event") != event:
                    continue
                recent.append(record)
    except OSError:
        return {"enabled": False, "items": [], "error": "audit log unavailable"}
    return {"enabled": True, "path": str(path), "items": list(recent)[-limit:]}


@router.get("/metrics", summary="In-process metrics and persistence stats")
def metrics(request: Request) -> dict[str, Any]:
    return {
        "metrics": request.app.state.metrics.snapshot(),
        "database": request.app.state.db.stats(),
        "screen_cache": request.app.state.screener.cache.stats(),
        "propagation_cache": propagation_cache_stats(),
        "parse_cache": parse_cache_stats(),
    }


@router.get("/metrics/prometheus", summary="Prometheus text exposition")
def prometheus_metrics(request: Request) -> Response:
    state = request.app.state
    metrics = state.metrics.snapshot()
    cache = state.screener.cache.stats()

    def _escape(value: str) -> str:
        return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", " ")

    lines = [
        "# HELP sda_requests_total Total HTTP requests observed.",
        "# TYPE sda_requests_total counter",
        f"sda_requests_total {metrics['requests']}",
        "# HELP sda_server_errors_total Total HTTP 5xx responses.",
        "# TYPE sda_server_errors_total counter",
        f"sda_server_errors_total {metrics['server_errors']}",
        "# HELP sda_uptime_seconds Process uptime.",
        "# TYPE sda_uptime_seconds gauge",
        f"sda_uptime_seconds {metrics['uptime_seconds']}",
        "# HELP sda_screen_cache_entries Cached screening results.",
        "# TYPE sda_screen_cache_entries gauge",
        f"sda_screen_cache_entries {cache['entries']}",
        "# HELP sda_screen_cache_hits_total Screening cache hits.",
        "# TYPE sda_screen_cache_hits_total counter",
        f"sda_screen_cache_hits_total {cache['hits']}",
        "# HELP sda_screen_cache_misses_total Screening cache misses.",
        "# TYPE sda_screen_cache_misses_total counter",
        f"sda_screen_cache_misses_total {cache['misses']}",
    ]
    fetched = state.catalog.snapshot.fetched_at
    age_days = (datetime.now(timezone.utc) - fetched).total_seconds() / 86400.0 if fetched else 0.0
    lines.extend(
        [
            "# HELP sda_catalog_age_days Age of the cached TLE catalogue.",
            "# TYPE sda_catalog_age_days gauge",
            f"sda_catalog_age_days {age_days:.3f}",
        ]
    )
    for tenant, count in metrics.get("tenants", {}).items():
        lines.append(f'sda_tenant_requests_total{{tenant="{_escape(tenant)}"}} {count}')
    for event, value in metrics["events"].items():
        lines.append(f'sda_event_total{{event="{_escape(event)}"}} {value}')
    for path, values in metrics["routes"].items():
        labels = f'path="{_escape(path)}"'
        lines.append(f"sda_route_requests_total{{{labels}}} {values['count']}")
        lines.append(f"sda_route_latency_p50_ms{{{labels}}} {values['p50_ms']}")
        lines.append(f"sda_route_latency_p95_ms{{{labels}}} {values['p95_ms']}")
        lines.append(f"sda_route_latency_p99_ms{{{labels}}} {values['p99_ms']}")
        lines.append(f"sda_route_latency_max_ms{{{labels}}} {values['max_ms']}")
    return Response(content="\n".join(lines) + "\n", media_type="text/plain; version=0.0.4")


@router.get("/cache", summary="Screening and propagation cache statistics")
def cache_stats(request: Request) -> dict[str, Any]:
    return {
        "screen": request.app.state.screener.cache.stats(),
        "propagation": propagation_cache_stats(),
        "parse": parse_cache_stats(),
    }


@router.delete(
    "/cache",
    status_code=204,
    summary="Clear screening and propagation caches",
    dependencies=[Depends(require_role(ROLE_ADMIN))],
)
def clear_cache(request: Request) -> Response:
    request.app.state.screener.clear_cache()
    from app.services.propagator import clear_propagation_cache

    clear_propagation_cache()
    from app.services.catalog import clear_parse_cache

    clear_parse_cache()
    request.app.state.metrics.increment("cache_clears")
    return Response(status_code=204)
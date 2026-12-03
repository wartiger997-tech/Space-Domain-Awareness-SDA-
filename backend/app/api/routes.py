"""HTTP routes for catalogue, propagation, screening, anomalies and reports."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import Response

from app.models.schemas import (
    AnomalyResponse,
    CatalogPage,
    CatalogSummary,
    ConjunctionRequest,
    ConjunctionResponse,
    HealthResponse,
    PropagationResponse,
    PropagateRequest,
)
from app.services.catalog import SourceGroup
from app.services.conjunction import summarize
from app.services.reports import cdm_json, render_pdf

router = APIRouter(tags=["sda"])


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _as_utc(value: datetime | None) -> datetime:
    if value is None:
        return _now()
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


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
    )


@router.get("/catalog", response_model=CatalogPage, summary="Search and page the catalogue")
def catalog(
    request: Request,
    search: str | None = Query(None, max_length=64),
    source: SourceGroup | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=500),
) -> CatalogPage:
    total, items = request.app.state.catalog.filter(
        search=search, source=source, limit=page_size, offset=(page - 1) * page_size
    )
    return CatalogPage(total=total, page=page, page_size=page_size, items=items)


@router.get("/catalog/{norad_id}", summary="Fetch one catalogue entry")
def catalog_entry(request: Request, norad_id: int) -> dict[str, Any]:
    entry = request.app.state.catalog.get(norad_id)
    if entry is None:
        raise HTTPException(status_code=404, detail=f"NORAD {norad_id} not found in cached catalogue")
    return entry.model_dump(mode="json")


@router.post("/propagate", response_model=PropagationResponse, summary="Propagate objects with SGP4")
def propagate(request: Request, body: PropagateRequest) -> PropagationResponse:
    state = request.app.state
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
    state = request.app.state
    body = body.model_copy(update={"start": _as_utc(body.start)})
    try:
        conjunctions = state.screener.screen(body)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    response = ConjunctionResponse(
        generated_at=_now(), request=body, count=len(conjunctions), conjunctions=conjunctions
    )
    state.last_screening = response
    screening_id = state.db.save_screening(response)
    state.metrics.increment("screenings")
    state.metrics.increment("conjunctions", len(conjunctions))
    state.audit.log(
        "screening",
        request.state.request_id,
        screening_id=screening_id,
        count=len(conjunctions),
        duration_hours=body.duration_hours,
    )
    return response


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


@router.post("/anomalies/detect", response_model=AnomalyResponse, summary="Detect maneuvers from TLE deltas")
def detect_anomalies(request: Request) -> AnomalyResponse:
    state = request.app.state
    compared, anomalies = state.detector.detect(state.catalog.snapshot.entries)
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
    state.metrics.increment("report_exports")
    state.audit.log(
        "report_export",
        request.state.request_id,
        conjunction_id=conjunction_id,
        format=format,
        bytes=len(content),
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{conjunction_id}.{format}"'},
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


@router.get("/metrics", summary="In-process metrics and persistence stats")
def metrics(request: Request) -> dict[str, Any]:
    return {
        "metrics": request.app.state.metrics.snapshot(),
        "database": request.app.state.db.stats(),
    }
"""Tests for iteration-6 features: propagation cache, quality and exports."""
from __future__ import annotations

import io
import zipfile
from datetime import datetime, timezone

from app.services.catalog import get_catalog
from app.services.propagator import (
    clear_propagation_cache,
    propagate_entries,
    propagation_cache_stats,
)


def test_propagation_cache_reuses_large_batches(catalog):
    clear_propagation_cache()
    entries = catalog.get_many(catalog.default_secondaries(100))
    start = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)
    before = propagation_cache_stats()
    first = propagate_entries(entries, start, 24.0, 60.0, "ECEF")
    second = propagate_entries(entries, start, 24.0, 60.0, "ECEF")
    assert first.positions.shape == second.positions.shape
    assert (first.positions == second.positions).all()
    after = propagation_cache_stats()
    assert after["hits"] - before["hits"] == 1
    assert after["misses"] - before["misses"] == 1
    clear_propagation_cache()


def test_catalog_quality_and_regimes(client):
    response = client.get("/api/catalog/quality")
    assert response.status_code == 200
    body = response.json()
    assert body["total"] > 1000
    assert sum(body["regimes"].values()) == body["total"]
    assert body["stale_count"] >= 0
    assert "age_buckets" in body

    summary = client.get("/api/catalog/summary")
    assert summary.status_code == 200
    assert sum(summary.json()["regimes"].values()) == summary.json()["total_objects"]


def test_orbit_regime_filter(client):
    response = client.get("/api/catalog", params={"regime": "LEO", "page": 1, "page_size": 10})
    assert response.status_code == 200
    items = response.json()["items"]
    assert items
    assert all(item["orbit_regime"] == "LEO" for item in items)


def test_screening_comparison_and_batch_export(client):
    first = client.post(
        "/api/conjunctions/screen",
        json={
            "primary_ids": [25544],
            "secondary_group": "debris",
            "duration_hours": 1,
            "coarse_step_seconds": 60,
            "max_results": 5,
        },
    )
    assert first.status_code == 200
    second = client.post(
        "/api/conjunctions/screen",
        json={
            "primary_ids": [25544],
            "secondary_group": "debris",
            "duration_hours": 2,
            "coarse_step_seconds": 60,
            "max_results": 5,
        },
    )
    assert second.status_code == 200

    comparison = client.get("/api/history/compare")
    assert comparison.status_code == 200
    body = comparison.json()
    assert "summary" in body
    assert body["summary"]["current_count"] >= 0

    batch = client.get("/api/reports/batch", params={"format": "json", "limit": 5})
    assert batch.status_code == 200
    assert batch.content.startswith(b"PK")
    archive = zipfile.ZipFile(io.BytesIO(batch.content))
    assert archive.namelist()
    assert all(name.endswith(".json") for name in archive.namelist())


def test_audit_tail_and_cache_stats(client):
    audit = client.get("/api/audit")
    assert audit.status_code == 200
    assert "items" in audit.json()

    cache = client.get("/api/cache")
    assert cache.status_code == 200
    body = cache.json()
    assert "screen" in body and "propagation" in body

    metrics = client.get("/api/metrics")
    assert "propagation_cache" in metrics.json()


def test_catalogue_singleton_is_shared():
    assert get_catalog() is get_catalog()
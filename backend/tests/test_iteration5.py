"""Tests for iteration-5 features: cache, geometry, watchlists and exports."""
from __future__ import annotations

from datetime import datetime, timezone

from app.models.schemas import AnomalyRequest, ConjunctionRequest
from app.services.anomaly import AnomalyDetector
from app.services.conjunction import ConjunctionScreener, b_plane_components


def _request(catalog) -> ConjunctionRequest:
    return ConjunctionRequest(
        primary_ids=[25544],
        secondary_ids=catalog.default_secondaries(30),
        start=datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc),
        duration_hours=2,
        coarse_step_seconds=60,
        fine_step_seconds=1,
        max_results=5,
    )


def test_screening_cache_hits_on_identical_request(catalog):
    screener = ConjunctionScreener(catalog)
    request = _request(catalog)
    first = screener.screen(request)
    assert screener.last_cache_hit is False
    second = screener.screen(request)
    assert screener.last_cache_hit is True
    assert [c.conjunction_id for c in first] == [c.conjunction_id for c in second]
    stats = screener.cache.stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 1


def test_conjunction_geometry_is_populated(catalog):
    screener = ConjunctionScreener(catalog)
    conjunctions = screener.screen(_request(catalog))
    assert conjunctions
    for conjunction in conjunctions:
        assert len(conjunction.relative_position_ecef_km) == 3
        assert len(conjunction.relative_velocity_ecef_km_s) == 3
        assert "e1_km" in conjunction.b_plane_components_km
        assert "e2_km" in conjunction.b_plane_components_km


def test_b_plane_components_are_orthogonal_to_velocity():
    components = b_plane_components([1.0, 2.0, 3.0], [0.0, 0.0, 1.0])
    assert components["radial_km"] == 3.0
    assert abs(components["e1_km"]) + abs(components["e2_km"]) > 0.0


def test_watchlist_crud_and_screen(client):
    created = client.post(
        "/api/watchlists",
        json={
            "name": "ISS debris watch",
            "primary_ids": [25544],
            "secondary_group": "debris",
            "duration_hours": 1,
            "coarse_step_seconds": 60,
            "max_results": 3,
        },
    )
    assert created.status_code == 201
    watchlist = created.json()
    watchlist_id = watchlist["id"]
    try:
        listed = client.get("/api/watchlists")
        assert listed.status_code == 200
        assert any(item["id"] == watchlist_id for item in listed.json()["items"])

        screened = client.post(f"/api/watchlists/{watchlist_id}/screen")
        assert screened.status_code == 200
        assert screened.json()["count"] <= 3
    finally:
        deleted = client.delete(f"/api/watchlists/{watchlist_id}")
        assert deleted.status_code == 204
    assert client.get(f"/api/watchlists/{watchlist_id}").status_code == 404


def test_catalog_diff_endpoint(client):
    response = client.get("/api/catalog/diff")
    assert response.status_code == 200
    body = response.json()
    assert body["compared"] > 1000
    assert "added" in body and "removed" in body and "changed" in body


def test_csv_and_prometheus_exports(client):
    screen = client.post(
        "/api/conjunctions/screen",
        json={
            "primary_ids": [25544],
            "secondary_group": "debris",
            "duration_hours": 1,
            "coarse_step_seconds": 60,
            "max_results": 3,
        },
    )
    assert screen.status_code == 200

    csv_response = client.get("/api/conjunctions/export.csv")
    assert csv_response.status_code == 200
    assert csv_response.headers["content-type"].startswith("text/csv")
    assert "conjunction_id" in csv_response.text

    prometheus = client.get("/api/metrics/prometheus")
    assert prometheus.status_code == 200
    assert "sda_requests_total" in prometheus.text
    assert "sda_screen_cache_hits_total" in prometheus.text


def test_configurable_anomaly_thresholds(catalog):
    detector = AnomalyDetector(catalog.settings.history_dir)
    strict = AnomalyRequest(
        inclination_threshold_deg=10.0,
        sma_threshold_km=1000.0,
        raan_threshold_deg=180.0,
        mean_motion_threshold_percent=100.0,
    )
    _, strict_anomalies = detector.detect(catalog.snapshot.entries, thresholds=strict)
    sensitive = AnomalyRequest(
        inclination_threshold_deg=0.0001,
        sma_threshold_km=0.0001,
        raan_threshold_deg=0.0001,
        mean_motion_threshold_percent=0.0001,
        max_gap_hours=720.0,
    )
    _, sensitive_anomalies = detector.detect(catalog.snapshot.entries, thresholds=sensitive)
    assert len(sensitive_anomalies) >= len(strict_anomalies)

def test_search_multiplier_preserves_candidate_pairs(catalog):
    baseline = ConjunctionScreener(catalog)
    baseline.search_multiplier = 1
    accelerated = ConjunctionScreener(catalog)
    accelerated.search_multiplier = 4
    request = _request(catalog).model_copy(update={"max_results": 50})
    slow = baseline.screen(request)
    fast = accelerated.screen(request)
    assert slow and fast
    slow_pairs = {(c.primary_norad_id, c.secondary_norad_id) for c in slow}
    fast_pairs = {(c.primary_norad_id, c.secondary_norad_id) for c in fast}
    # The wider search gate may nominate extra candidates, but it must not
    # lose any pair found by the fine-grained search.
    assert slow_pairs <= fast_pairs
    slow_tca = {(c.primary_norad_id, c.secondary_norad_id): c.tca for c in slow}
    for conjunction in fast:
        key = (conjunction.primary_norad_id, conjunction.secondary_norad_id)
        if key not in slow_tca:
            continue
        assert abs((conjunction.tca - slow_tca[key]).total_seconds()) <= 2.0

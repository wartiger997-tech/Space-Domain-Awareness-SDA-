"""End-to-end API tests using the real cached catalogue."""
from __future__ import annotations

from datetime import datetime, timezone


def test_health(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["catalog_objects"] > 1000


def test_catalog_search_and_detail(client):
    page = client.get("/api/catalog", params={"page": 1, "page_size": 5})
    assert page.status_code == 200
    assert len(page.json()["items"]) == 5

    detail = client.get("/api/catalog/25544")
    assert detail.status_code == 200
    assert detail.json()["name"].startswith("ISS")


def test_propagate(client):
    response = client.post(
        "/api/propagate",
        json={
            "norad_ids": [25544],
            "start": "2026-12-03T12:00:00Z",
            "duration_hours": 0.1,
            "step_seconds": 60,
            "frame": "ECEF",
        },
    )
    assert response.status_code == 200
    body = response.json()
    assert len(body["times"]) == 7
    assert len(body["samples"]) == 7
    assert len(body["samples"][0]) == 1


def test_anomaly_endpoint(client):
    response = client.post("/api/anomalies/detect")
    assert response.status_code == 200
    body = response.json()
    assert body["compared_objects"] > 1000
    assert isinstance(body["anomalies"], list)


def test_screen_and_export(client):
    screen = client.post(
        "/api/conjunctions/screen",
        json={
            "primary_ids": [25544],
            "secondary_ids": [],
            "secondary_group": "debris",
            "start": "2026-12-03T12:00:00Z",
            "duration_hours": 2,
            "coarse_step_seconds": 60,
            "fine_step_seconds": 1,
            "max_results": 5,
        },
    )
    assert screen.status_code == 200
    conjunctions = screen.json()["conjunctions"]
    assert len(conjunctions) <= 5

    summary = client.get("/api/summary")
    assert summary.status_code == 200
    assert summary.json()["catalogue"]["total"] > 1000

    if conjunctions:
        conjunction_id = conjunctions[0]["conjunction_id"]
        cdm = client.get(f"/api/reports/cdm/{conjunction_id}", params={"format": "json"})
        assert cdm.status_code == 200
        assert cdm.headers["content-type"].startswith("application/json")
        pdf = client.get(f"/api/reports/cdm/{conjunction_id}", params={"format": "pdf"})
        assert pdf.status_code == 200
        assert pdf.content.startswith(b"%PDF")

def test_history_and_metrics(client):
    screen = client.post(
        "/api/conjunctions/screen",
        json={
            "primary_ids": [25544],
            "secondary_group": "debris",
            "duration_hours": 1,
            "coarse_step_seconds": 60,
            "fine_step_seconds": 1,
            "max_results": 3,
        },
    )
    assert screen.status_code == 200

    history = client.get("/api/history/screenings")
    assert history.status_code == 200
    assert history.json()["items"]

    metrics = client.get("/api/metrics")
    assert metrics.status_code == 200
    body = metrics.json()
    assert body["metrics"]["requests"] > 0
    assert "database" in body

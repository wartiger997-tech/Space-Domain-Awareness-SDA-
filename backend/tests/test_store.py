"""Tests for SQLite persistence and audit logging."""
from __future__ import annotations

from datetime import datetime, timezone

from app.models.schemas import (
    AnomalyResponse,
    Conjunction,
    ConjunctionRequest,
    ConjunctionResponse,
)
from app.services.observability import AuditLog, Metrics
from app.services.store import Database


def _conjunction() -> Conjunction:
    now = datetime.now(timezone.utc)
    return Conjunction(
        conjunction_id="CDM-TEST",
        primary_norad_id=25544,
        primary_name="ISS",
        secondary_norad_id=29741,
        secondary_name="DEB",
        tca=now,
        miss_distance_km=1.5,
        relative_velocity_km_s=8.0,
        probability_of_collision=1e-6,
        risk_level="red",
        risk_score=80.0,
        primary_position_ecef_km=[1.0, 2.0, 3.0],
        secondary_position_ecef_km=[1.1, 2.1, 3.1],
        screening_window_hours=24.0,
        covariance_sigma_km=1.0,
        hard_body_radius_km=0.01,
    )


def test_database_roundtrip(tmp_path):
    db = Database(tmp_path / "sda.db")
    assert db.enabled
    conjunction = _conjunction()
    response = ConjunctionResponse(
        generated_at=datetime.now(timezone.utc),
        request=ConjunctionRequest(primary_ids=[25544]),
        count=1,
        conjunctions=[conjunction],
    )
    screening_id = db.save_screening(response)
    assert screening_id == 1
    assert db.get_conjunction("CDM-TEST") is not None
    assert len(db.list_screenings()) == 1
    assert db.get_screening(screening_id)["count"] == 1

    db.save_report("CDM-TEST", "json", b'{"ok": true}')
    assert db.get_report("CDM-TEST", "json") == b'{"ok": true}'

    anomaly = AnomalyResponse(generated_at=datetime.now(timezone.utc), compared_objects=1, anomalies=[])
    assert db.save_anomalies(anomaly) == 1
    stats = db.stats()
    assert stats["enabled"] is True
    assert stats["counts"]["screenings"] == 1
    db.close()


def test_database_disabled_when_path_missing():
    db = Database(None)
    assert not db.enabled
    assert db.list_screenings() == []
    assert db.get_conjunction("missing") is None


def test_metrics_counters_and_latency():
    metrics = Metrics()
    metrics.observe("/api/health", 1.0, 200)
    metrics.observe("/api/health", 3.0, 200)
    metrics.increment("screenings")
    snapshot = metrics.snapshot()
    assert snapshot["requests"] == 2
    assert snapshot["events"]["screenings"] == 1
    assert snapshot["routes"]["/api/health"]["count"] == 2
    assert snapshot["routes"]["/api/health"]["p95_ms"] >= 1.0


def test_audit_log_writes_jsonl(tmp_path):
    path = tmp_path / "audit.jsonl"
    audit = AuditLog(path)
    audit.log("screening", "req-1", count=3)
    audit.log("report_export", "req-2", format="pdf", bytes=1024)
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    assert '"event":"screening"' in lines[0]
    assert '"event":"report_export"' in lines[1]
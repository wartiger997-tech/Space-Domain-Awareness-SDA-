"""Tests for historical TLE anomaly detection."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from app.services.anomaly import AnomalyDetector, load_snapshots
from app.services.catalog import parse_tle

L1 = "1 25544U 98067A   24001.50000000  .00016717  00000-0  10270-3 0  9000"
L2 = "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537"


def _write_snapshot(path, timestamp, line2):
    payload = {
        "schema": "sda.tle.snapshot/1",
        "timestamp": timestamp.isoformat(),
        "entries": [{"name": "ISS", "line1": L1, "line2": line2, "source": "active"}],
    }
    path.write_text(json.dumps(payload), encoding="utf-8")


def test_detector_flags_inclination_change(tmp_path):
    current = parse_tle(L1, L2, "active", "ISS")
    changed = L2[:8] + " 51.8116" + L2[16:]
    _write_snapshot(
        tmp_path / "snapshot_20240101T000000Z.json",
        datetime(2024, 1, 1, tzinfo=timezone.utc),
        changed,
    )
    compared, anomalies = AnomalyDetector(tmp_path).detect([current])
    assert compared == 1
    assert len(anomalies) == 1
    assert anomalies[0].norad_id == 25544
    assert abs(anomalies[0].delta_inclination_deg) > 0.1
    assert anomalies[0].reasons


def test_detector_ignores_stable_objects(tmp_path):
    current = parse_tle(L1, L2, "active", "ISS")
    _write_snapshot(
        tmp_path / "snapshot_20240101T000000Z.json",
        datetime(2024, 1, 1, tzinfo=timezone.utc),
        L2,
    )
    compared, anomalies = AnomalyDetector(tmp_path).detect([current])
    assert compared == 1
    assert anomalies == []


def test_load_snapshots_skips_bad_files(tmp_path):
    (tmp_path / "snapshot_bad.json").write_text("{not json", encoding="utf-8")
    _write_snapshot(
        tmp_path / "snapshot_20240101T000000Z.json",
        datetime(2024, 1, 1, tzinfo=timezone.utc),
        L2,
    )
    snapshots = load_snapshots(tmp_path)
    assert len(snapshots) == 1
    assert 25544 in snapshots[0].entries
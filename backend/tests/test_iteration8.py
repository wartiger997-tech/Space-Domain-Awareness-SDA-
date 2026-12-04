"""Iteration 8: SSE replay, tenant accounting, report archive, status, release manifests."""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import get_settings
from app.services.archive import ReportArchive
from app.services.events import EventHistory


def _fresh_client(monkeypatch, **env: str) -> TestClient:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    from app.main import create_app

    return TestClient(create_app())


def test_event_history_replay_buffer():
    history = EventHistory(max_events=3)
    first = history.append("screening", {"n": 1})
    history.append("screening", {"n": 2})
    history.append("anomaly_scan", {"n": 3})
    history.append("screening", {"n": 4})
    assert first["id"] == 1
    assert history.latest_id() == 4
    # The buffer is bounded to the last three events.
    assert [item["data"]["n"] for item in history.since(0)] == [2, 3, 4]
    assert [item["data"]["n"] for item in history.since(2)] == [3, 4]
    assert history.stats()["events"] == 3


def test_report_archive_store_list_and_retention(tmp_path: Path):
    archive = ReportArchive(tmp_path, retention_days=1)
    entry = archive.store("cdm-1.json", b'{"a":1}')
    assert entry is not None and entry.sha256
    assert archive.get("cdm-1.json") == b'{"a":1}'
    assert archive.list()[0]["name"] == "cdm-1.json"
    # Age the manifest entry beyond the retention window.
    manifest = tmp_path / "manifest.jsonl"
    record = json.loads(manifest.read_text().splitlines()[0])
    record["created_at"] = "2020-01-01T00:00:00+00:00"
    manifest.write_text(json.dumps(record) + "\n")
    archive.store("cdm-2.json", b'{"a":2}')
    names = [item["name"] for item in archive.list()]
    assert names == ["cdm-2.json"]
    assert not (tmp_path / "cdm-1.json").exists()


def test_release_manifest_roundtrip(tmp_path: Path):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import release_manifest

    payload = tmp_path / "sbom.json"
    payload.write_text('{"bomFormat":"CycloneDX"}')
    manifest_path = tmp_path / "release-manifest.json"
    manifest = release_manifest.create("secret", [str(payload)], manifest_path)
    assert manifest["files"][0]["sha256"]
    assert release_manifest.verify("secret", manifest_path)
    payload.write_text('{"tampered":true}')
    assert not release_manifest.verify("secret", manifest_path)


def test_status_and_tenants(monkeypatch):
    monkeypatch.setenv("SDA_API_KEYS", '{"tenant-key":"operator"}')
    monkeypatch.setenv("SDA_TENANT_KEYS", '{"tenant-key":"acme"}')
    monkeypatch.setenv("SDA_TENANT_MAX_OBJECTS", "1")
    with _fresh_client(monkeypatch) as client:
        status = client.get("/api/status", headers={"X-API-Key": "tenant-key"}).json()
        assert status["status"] in {"ok", "degraded"}
        assert status["catalogue"]["objects"] > 1000
        assert "cache_hit_rate" in status["screening"]

        # Tenant cap is enforced per request.
        blocked = client.post(
            "/api/propagate",
            headers={"X-API-Key": "tenant-key"},
            json={"norad_ids": [25544, 20580], "duration_hours": 0.1, "step_seconds": 60},
        )
        assert blocked.status_code == 403

        tenants = client.get("/api/tenants", headers={"X-API-Key": "tenant-key"}).json()
        assert tenants["configured"] == {"acme": 0}
        assert tenants["requests"].get("acme", 0) >= 1
        assert tenants["max_objects_per_request"] == 1
    get_settings.cache_clear()


def test_archive_endpoint_and_sse_replay(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("SDA_ARCHIVE_DIR", str(tmp_path))
    with _fresh_client(monkeypatch) as client:
        screen = client.post(
            "/api/conjunctions/screen",
            json={"primary_ids": [25544], "secondary_group": "debris", "duration_hours": 1},
        )
        assert screen.status_code == 200
        conjunction_id = screen.json()["conjunctions"][0]["conjunction_id"]
        exported = client.get(f"/api/reports/cdm/{conjunction_id}", params={"format": "json"})
        assert exported.status_code == 200

        archive = client.get("/api/reports/archive").json()["items"]
        assert any(item["name"].startswith(conjunction_id) for item in archive)
        name = archive[0]["name"]
        assert client.get(f"/api/reports/archive/{name}").status_code == 200

        # A reconnecting client replays the screening event.
        with client.stream("GET", "/api/events/stream", headers={"Last-Event-ID": "0"}) as response:
            lines = response.iter_lines()
            assert next(lines).startswith("id: ")
            assert next(lines) == "event: screening"
    get_settings.cache_clear()
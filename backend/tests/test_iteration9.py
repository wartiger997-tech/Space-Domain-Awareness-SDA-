"""Iteration 9: S3 archive signing, tenant rate limits, trace propagation, status page."""
from __future__ import annotations

from pathlib import Path

import yaml
from fastapi.testclient import TestClient

from app.config import get_settings
from app.services.archive import S3ReportArchive, create_archive


def _fresh_client(monkeypatch, **env: str) -> TestClient:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    from app.main import create_app

    return TestClient(create_app())


def test_s3_archive_signing_is_deterministic():
    archive = S3ReportArchive(
        bucket="sda-reports",
        prefix="evidence",
        endpoint="https://minio.internal:9000",
        region="us-east-1",
        access_key="AKIA_TEST",
        secret_key="SECRET_TEST",
    )
    first = archive._headers("PUT", "evidence/cdm-1.json", b'{"a":1}')
    second = archive._headers("PUT", "evidence/cdm-1.json", b'{"a":1}')
    assert first["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIA_TEST/")
    assert first["x-amz-content-sha256"] == second["x-amz-content-sha256"]
    # Same second → same signature; different payload → different signature.
    different = archive._headers("PUT", "evidence/cdm-1.json", b'{"a":2}')
    assert first["Authorization"] != different["Authorization"]
    assert "SignedHeaders=host;x-amz-content-sha256;x-amz-date" in first["Authorization"]


def test_create_archive_selects_backend(monkeypatch):
    monkeypatch.setenv("SDA_ARCHIVE_BACKEND", "s3")
    monkeypatch.setenv("SDA_ARCHIVE_BUCKET", "bucket")
    monkeypatch.setenv("SDA_ARCHIVE_ACCESS_KEY", "key")
    monkeypatch.setenv("SDA_ARCHIVE_SECRET_KEY", "secret")
    get_settings.cache_clear()
    archive = create_archive(get_settings())
    assert archive.backend == "s3"
    assert archive.enabled
    get_settings.cache_clear()


def test_trace_id_propagation(monkeypatch):
    with _fresh_client(monkeypatch) as client:
        response = client.get(
            "/api/health", headers={"traceparent": "00-4bf92f3577b34da6a3ce929d0e0e4736-00f067aa0ba902b7-01"}
        )
        assert response.status_code == 200
        assert response.headers["x-trace-id"] == "4bf92f3577b34da6a3ce929d0e0e4736"
        generated = client.get("/api/health")
        assert len(generated.headers["x-trace-id"]) == 32


def test_tenant_rate_limit(monkeypatch):
    monkeypatch.setenv("SDA_API_KEYS", '{"tenant-key":"operator"}')
    monkeypatch.setenv("SDA_TENANT_KEYS", '{"tenant-key":"acme"}')
    monkeypatch.setenv("SDA_TENANT_RATE_LIMIT_PER_MINUTE", "1")
    with _fresh_client(monkeypatch) as client:
        first = client.get("/api/catalog?page_size=1", headers={"X-API-Key": "tenant-key"})
        second = client.get("/api/catalog?page_size=1", headers={"X-API-Key": "tenant-key"})
        assert first.status_code == 200
        assert second.status_code == 429
        assert second.headers["Retry-After"] == "60"
    get_settings.cache_clear()


def test_status_page_and_recording_rules(monkeypatch):
    with _fresh_client(monkeypatch) as client:
        page = client.get("/status")
        assert page.status_code == 200
        assert "text/html" in page.headers["content-type"]
        assert "SDA Operational Status" in page.text
    get_settings.cache_clear()

    rules = yaml.safe_load(
        (Path(__file__).resolve().parents[2] / "deploy" / "monitoring" / "recording-rules.yml").read_text()
    )
    names = {rule["record"] for group in rules["groups"] for rule in group["rules"] if "record" in rule}
    assert "sda:slo_error_budget_burn_rate1h" in names
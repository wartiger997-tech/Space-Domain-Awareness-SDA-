"""Iteration 7: RBAC, signed exports, SSE events and offline entitlements."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app.config import get_settings
from app.services.auth import (
    ROLE_ADMIN,
    ROLE_OPERATOR,
    ROLE_VIEWER,
    load_roles,
    parse_roles,
    resolve_role,
    role_at_least,
)
from app.services.entitlements import (
    LicenseError,
    issue_license,
    load_license,
    verify_license,
)
from app.services.signing import sign_bytes, verify_bytes


class _Settings:
    def __init__(self, api_key: str = "", api_keys: dict[str, str] | None = None) -> None:
        self.api_key = api_key
        self.api_keys = api_keys or {}


def test_parse_and_resolve_roles():
    assert parse_roles('{"a":"viewer","b":"admin","c":"root"}') == {
        "a": "viewer",
        "b": "admin",
    }
    assert parse_roles("not-json") == {}
    roles = load_roles(_Settings(api_key="admin-key", api_keys={"v": "viewer"}))
    assert resolve_role("admin-key", roles) == ROLE_ADMIN
    assert resolve_role("v", roles) == ROLE_VIEWER
    assert resolve_role("missing", roles) is None
    assert role_at_least(ROLE_ADMIN, ROLE_OPERATOR)
    assert not role_at_least(ROLE_VIEWER, ROLE_OPERATOR)


def test_sign_and_verify_roundtrip():
    secret = "top-secret"
    payload = b'{"message_id":"cdm-1"}'
    signature = sign_bytes(secret, payload)
    assert signature.startswith("sha256=")
    assert verify_bytes(secret, payload, signature)
    assert not verify_bytes(secret, payload + b" ", signature)
    assert not verify_bytes(secret, payload, None)


def test_license_issue_verify_and_expiry():
    secret = "licence-secret"
    now = datetime(2026, 1, 1, tzinfo=timezone.utc)
    token = issue_license(
        secret,
        customer="Acme",
        max_objects=1234,
        issued_at=now,
        expires_at=now + timedelta(days=30),
    )
    licence = verify_license(secret, token, now=now + timedelta(days=1))
    assert licence.customer == "Acme"
    assert licence.max_objects == 1234
    assert licence.days_left(now=now + timedelta(days=1)) == 29
    assert load_license(secret, "") is None
    with pytest.raises(LicenseError):
        verify_license(secret, token, now=now + timedelta(days=31))
    with pytest.raises(LicenseError):
        verify_license("other", token)


def _fresh_client(monkeypatch, **env: str) -> TestClient:
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    from app.main import create_app

    return TestClient(create_app())


def test_rbac_roles(monkeypatch):
    monkeypatch.setenv("SDA_API_KEYS", '{"viewer-key":"viewer","operator-key":"operator"}')
    get_settings.cache_clear()
    from app.main import create_app

    with TestClient(create_app()) as client:
        assert client.get("/api/whoami", headers={"X-API-Key": "viewer-key"}).json()["role"] == "viewer"
        # Viewer may read.
        assert client.get("/api/catalog?page_size=1", headers={"X-API-Key": "viewer-key"}).status_code == 200
        # Viewer may not write.
        blocked = client.post(
            "/api/conjunctions/screen",
            headers={"X-API-Key": "viewer-key"},
            json={"primary_ids": [25544], "secondary_group": "debris", "duration_hours": 1},
        )
        assert blocked.status_code == 403
        # Operator may write.
        allowed = client.post(
            "/api/conjunctions/screen",
            headers={"X-API-Key": "operator-key"},
            json={"primary_ids": [25544], "secondary_group": "debris", "duration_hours": 1},
        )
        assert allowed.status_code == 200
        # Only admin may clear caches.
        assert client.delete("/api/cache", headers={"X-API-Key": "operator-key"}).status_code == 403
        assert client.delete("/api/cache", headers={"X-API-Key": "viewer-key"}).status_code == 403
    get_settings.cache_clear()


def test_signed_cdm_export(monkeypatch):
    monkeypatch.setenv("SDA_SIGNING_SECRET", "export-secret")
    with _fresh_client(monkeypatch) as client:
        screen = client.post(
            "/api/conjunctions/screen",
            json={"primary_ids": [25544], "secondary_group": "debris", "duration_hours": 1},
        )
        assert screen.status_code == 200
        conjunction_id = screen.json()["conjunctions"][0]["conjunction_id"]
        signed = client.get(
            "/api/reports/cdm/" + conjunction_id,
            params={"format": "json", "sign": True},
        )
        assert signed.status_code == 200
        assert signed.headers["x-cdm-signature"].startswith("sha256=")
        assert verify_bytes("export-secret", signed.content, signed.headers["x-cdm-signature"])
        # Batch export embeds a signed manifest.
        batch = client.get("/api/reports/batch", params={"format": "json", "limit": 5})
        assert batch.status_code == 200
        import io
        import json
        import zipfile

        with zipfile.ZipFile(io.BytesIO(batch.content)) as archive:
            manifest = json.loads(archive.read("manifest.json"))
        assert manifest["algorithm"] == "HMAC-SHA256"
        assert manifest["files"]
    get_settings.cache_clear()


def test_license_status_and_entitlement(monkeypatch):
    secret = "licence-secret"
    token = issue_license(secret, customer="Acme", max_objects=1)
    monkeypatch.setenv("SDA_SIGNING_SECRET", secret)
    monkeypatch.setenv("SDA_LICENSE", token)
    with _fresh_client(monkeypatch) as client:
        status = client.get("/api/license").json()
        assert status["licensed"] is True
        assert status["customer"] == "Acme"
        # Two objects exceed the one-object entitlement.
        blocked = client.post(
            "/api/propagate",
            json={"norad_ids": [25544, 20580], "duration_hours": 0.1, "step_seconds": 60},
        )
        assert blocked.status_code == 403
    get_settings.cache_clear()


def test_sse_stream_emits_ready(monkeypatch):
    with _fresh_client(monkeypatch) as client:
        with client.stream("GET", "/api/events/stream") as response:
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/event-stream")
            lines = response.iter_lines()
            assert next(lines) == "event: ready"
            assert next(lines) == 'data: {"status": "ok"}'
    get_settings.cache_clear()
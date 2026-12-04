"""Offline licence/entitlement tokens.

A licence is a base64url payload plus an HMAC-SHA256 tag, issued with a shared
secret.  It is checked locally on every relevant request, so no licence server
is required in an air-gapped deployment.

Token format::

    base64url(json_payload) + "." + base64url(hmac_sha256(secret, payload))

Payload fields: ``customer``, ``edition``, ``max_objects``, ``issued_at``,
``expires_at`` (ISO-8601 UTC).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

TOKEN_VERSION = 1


class LicenseError(ValueError):
    """Raised when a licence token is malformed, tampered or expired."""


@dataclass(frozen=True)
class License:
    customer: str
    edition: str
    max_objects: int
    issued_at: datetime
    expires_at: datetime

    def to_dict(self) -> dict[str, Any]:
        return {
            "customer": self.customer,
            "edition": self.edition,
            "max_objects": self.max_objects,
            "issued_at": self.issued_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
        }

    def days_left(self, now: datetime | None = None) -> int:
        now = now or datetime.now(timezone.utc)
        return max(0, int((self.expires_at - now).total_seconds() // 86400))


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode(value + padding)


def _tag(secret: str, payload: bytes) -> bytes:
    return hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).digest()


def issue_license(
    secret: str,
    customer: str,
    edition: str = "enterprise",
    max_objects: int = 5000,
    expires_at: datetime | None = None,
    issued_at: datetime | None = None,
) -> str:
    if not secret:
        raise LicenseError("A signing secret is required to issue a licence")
    issued_at = issued_at or datetime.now(timezone.utc)
    expires_at = expires_at or issued_at.replace(year=issued_at.year + 1)
    payload = {
        "version": TOKEN_VERSION,
        "customer": customer,
        "edition": edition,
        "max_objects": int(max_objects),
        "issued_at": issued_at.isoformat(),
        "expires_at": expires_at.isoformat(),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    return f"{_b64encode(raw)}.{_b64encode(_tag(secret, raw))}"


def verify_license(secret: str, token: str, now: datetime | None = None) -> License:
    if not secret or not token or "." not in token:
        raise LicenseError("Licence is not configured")
    payload_b64, tag_b64 = token.split(".", 1)
    try:
        raw = _b64decode(payload_b64)
        tag = _b64decode(tag_b64)
    except (ValueError, TypeError) as exc:  # pragma: no cover - defensive
        raise LicenseError("Malformed licence token") from exc
    if not hmac.compare_digest(tag, _tag(secret, raw)):
        raise LicenseError("Licence signature mismatch")
    try:
        data = json.loads(raw.decode("utf-8"))
        issued_at = datetime.fromisoformat(data["issued_at"])
        expires_at = datetime.fromisoformat(data["expires_at"])
    except (KeyError, ValueError, UnicodeDecodeError) as exc:
        raise LicenseError("Malformed licence payload") from exc
    if issued_at.tzinfo is None:
        issued_at = issued_at.replace(tzinfo=timezone.utc)
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    if now > expires_at:
        raise LicenseError("Licence has expired")
    return License(
        customer=str(data.get("customer", "")),
        edition=str(data.get("edition", "enterprise")),
        max_objects=int(data.get("max_objects", 0)),
        issued_at=issued_at,
        expires_at=expires_at,
    )


def load_license(secret: str, token: str) -> License | None:
    """Return a licence, or ``None`` when no token is configured."""
    if not token:
        return None
    return verify_license(secret, token)
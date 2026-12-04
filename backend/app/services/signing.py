"""Detached HMAC signatures for exported CDM evidence packs.

The signature is deliberately a plain HMAC-SHA256 over the exact exported
bytes.  It gives an air-gapped operator a way to prove a CDM was produced by a
specific appliance and has not been modified, without pulling in a PKI stack.
"""
from __future__ import annotations

import hashlib
import hmac

SIGNATURE_PREFIX = "sha256="


def sign_bytes(secret: str, payload: bytes) -> str:
    """Return ``sha256=<hex>`` for ``payload``."""
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return f"{SIGNATURE_PREFIX}{digest}"


def verify_bytes(secret: str, payload: bytes, signature: str | None) -> bool:
    if not signature:
        return False
    expected = sign_bytes(secret, payload)
    return hmac.compare_digest(expected, signature)


def manifest_entry(name: str, payload: bytes, secret: str) -> dict[str, str]:
    return {
        "file": name,
        "bytes": str(len(payload)),
        "sha256": hashlib.sha256(payload).hexdigest(),
        "signature": sign_bytes(secret, payload),
    }
"""Role-based access control helpers.

Authentication is intentionally simple so the service stays dependency-free and
air-gap friendly: clients present an API key, and each key maps to a role.

Roles (ascending privilege):

``viewer``
    Read-only access to catalogue, screening, history, metrics and reports.
``operator``
    Viewer plus write actions: screening, anomaly scans, watchlists, exports.
``admin``
    Operator plus administrative actions such as clearing caches.

When ``SDA_API_KEY`` is set it is treated as an admin key for backwards
compatibility.  ``SDA_API_KEYS`` accepts a JSON object mapping keys to roles.
"""
from __future__ import annotations

import hmac
import json
import os
from typing import Any, Iterable, Mapping

ROLE_VIEWER = "viewer"
ROLE_OPERATOR = "operator"
ROLE_ADMIN = "admin"

ROLE_RANK: dict[str, int] = {
    ROLE_VIEWER: 1,
    ROLE_OPERATOR: 2,
    ROLE_ADMIN: 3,
}

VALID_ROLES = tuple(ROLE_RANK)


def parse_roles(raw: str | None) -> dict[str, str]:
    """Parse the ``SDA_API_KEYS`` JSON mapping, ignoring invalid entries."""
    if not raw or not raw.strip():
        return {}
    try:
        parsed: Any = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, Mapping):
        return {}
    roles: dict[str, str] = {}
    for key, role in parsed.items():
        if isinstance(key, str) and key and isinstance(role, str) and role in ROLE_RANK:
            roles[key] = role
    return roles


def parse_tenant_map(raw: str | None) -> dict[str, str]:
    """Parse the ``SDA_TENANT_KEYS`` JSON mapping (key→tenant name)."""
    if not raw or not raw.strip():
        return {}
    try:
        parsed: Any = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(parsed, Mapping):
        return {}
    return {
        key: str(tenant)
        for key, tenant in parsed.items()
        if isinstance(key, str) and key and isinstance(tenant, str) and tenant
    }


def load_roles(settings: Any) -> dict[str, str]:
    """Build the key→role map from settings (``api_key`` + ``api_keys``)."""
    roles: dict[str, str] = {}
    api_key = getattr(settings, "api_key", "") or ""
    if api_key:
        roles[api_key] = ROLE_ADMIN
    for key, role in (getattr(settings, "api_keys", None) or {}).items():
        roles[key] = role
    return roles


def load_tenants(settings: Any) -> dict[str, str]:
    """Build the key→tenant map from ``SDA_TENANT_KEYS`` (JSON)."""
    raw = getattr(settings, "tenant_keys", None) or {}
    return {key: str(tenant) for key, tenant in raw.items() if key and tenant}


def resolve_tenant(provided: str | None, tenants: Mapping[str, str]) -> str | None:
    if not provided:
        return None
    matched: str | None = None
    for key, tenant in tenants.items():
        if hmac.compare_digest(provided, key):
            matched = tenant
    return matched


def resolve_role(provided: str | None, roles: Mapping[str, str]) -> str | None:
    """Return the role for ``provided`` using constant-time comparison."""
    if not provided:
        return None
    matched: str | None = None
    for key, role in roles.items():
        if hmac.compare_digest(provided, key):
            matched = role
    return matched


def role_at_least(role: str | None, minimum: str) -> bool:
    if not role:
        return False
    return ROLE_RANK.get(role, 0) >= ROLE_RANK.get(minimum, 0)


def roles_summary(roles: Iterable[str]) -> dict[str, int]:
    counts = {role: 0 for role in VALID_ROLES}
    for role in roles:
        if role in counts:
            counts[role] += 1
    return counts


def auth_enabled(settings: Any) -> bool:
    return bool(getattr(settings, "api_key", "") or getattr(settings, "api_keys", None))


def configured_key_count(settings: Any) -> int:
    return len(load_roles(settings))


def tenant_summary(tenants: Mapping[str, str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for tenant in tenants.values():
        counts[tenant] = counts.get(tenant, 0) + 1
    return counts


def _env_role_map() -> dict[str, str]:
    return parse_roles(os.getenv("SDA_API_KEYS", ""))
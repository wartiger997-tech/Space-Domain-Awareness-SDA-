"""Application configuration.

All settings are environment-driven so the same image can run in a dev
container, an air-gapped enclave, or a managed Kubernetes cluster.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

PACKAGE_ROOT = Path(__file__).resolve().parent
PROJECT_ROOT = PACKAGE_ROOT.parent


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


@dataclass(frozen=True)
class Settings:
    app_name: str = "SDA Orbital Conjunction Analyzer"
    environment: str = field(default_factory=lambda: os.getenv("SDA_ENV", "production"))
    log_level: str = field(default_factory=lambda: os.getenv("SDA_LOG_LEVEL", "INFO").upper())
    data_dir: Path = field(
        default_factory=lambda: Path(os.getenv("SDA_DATA_DIR", str(PACKAGE_ROOT / "data" / "tle")))
    )
    history_dir: Path = field(
        default_factory=lambda: Path(os.getenv("SDA_HISTORY_DIR", str(PACKAGE_ROOT / "data" / "tle" / "history")))
    )
    cache_dir: Path = field(
        default_factory=lambda: Path(os.getenv("SDA_CACHE_DIR", str(PACKAGE_ROOT.parent / ".cache")))
    )
    max_objects: int = field(default_factory=lambda: _env_int("SDA_MAX_OBJECTS", 500))
    max_primary_objects: int = field(default_factory=lambda: _env_int("SDA_MAX_PRIMARY_OBJECTS", 50))
    max_window_hours: int = field(default_factory=lambda: _env_int("SDA_MAX_WINDOW_HOURS", 72))
    default_window_hours: int = field(default_factory=lambda: _env_int("SDA_DEFAULT_WINDOW_HOURS", 24))
    conjunction_threshold_km: float = field(
        default_factory=lambda: float(os.getenv("SDA_CONJUNCTION_THRESHOLD_KM", "5.0"))
    )
    cors_origins: tuple[str, ...] = field(
        default_factory=lambda: tuple(
            o.strip() for o in os.getenv("SDA_CORS_ORIGINS", "*").split(",") if o.strip()
        )
    )
    enable_docs: bool = field(default_factory=lambda: _env_bool("SDA_ENABLE_DOCS", True))
    request_timeout_seconds: int = field(default_factory=lambda: _env_int("SDA_REQUEST_TIMEOUT", 120))
    api_key: str = field(default_factory=lambda: os.getenv("SDA_API_KEY", "").strip())
    rate_limit_per_minute: int = field(
        default_factory=lambda: _env_int("SDA_RATE_LIMIT_PER_MINUTE", 0)
    )
    audit_log_path: Path = field(
        default_factory=lambda: Path(os.getenv("SDA_AUDIT_LOG", ""))
    )
    database_path: Path = field(
        default_factory=lambda: Path(
            os.getenv("SDA_DATABASE_PATH", str(PACKAGE_ROOT.parent / ".cache" / "sda.db"))
        )
    )

    @property
    def is_air_gapped(self) -> bool:
        return os.getenv("SDA_AIR_GAPPED", "false").strip().lower() in {"1", "true", "yes", "on"}

    @property
    def auth_enabled(self) -> bool:
        return bool(self.api_key)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


def ensure_directories(settings: Settings | None = None) -> None:
    s = settings or get_settings()
    paths = [s.data_dir, s.history_dir, s.cache_dir]
    if s.audit_log_path.name:
        paths.append(s.audit_log_path.parent)
    if s.database_path.name:
        paths.append(s.database_path.parent)
    for path in paths:
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:
            # A read-only container may not be able to create the cache dir;
            # the service itself never needs to write to it.
            pass
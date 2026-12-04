"""Pydantic schemas shared by the API and internal services."""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

RiskLevel = Literal["green", "amber", "red"]
SourceGroup = Literal["active", "starlink", "debris", "history", "unknown"]
OrbitRegime = Literal["LEO", "MEO", "GEO", "HEO", "unknown"]
Frame = Literal["ECI", "ECEF", "GEODETIC"]


class ORMModel(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class CatalogEntry(ORMModel):
    norad_id: int
    name: str
    source: SourceGroup
    line1: str
    line2: str
    epoch: datetime
    inclination_deg: float
    raan_deg: float
    eccentricity: float
    arg_perigee_deg: float
    mean_anomaly_deg: float
    mean_motion_rev_day: float
    bstar: float
    semi_major_axis_km: float
    apogee_km: float
    perigee_km: float
    period_minutes: float
    orbit_regime: OrbitRegime = "unknown"


class CatalogPage(BaseModel):
    total: int
    page: int
    page_size: int
    items: list[CatalogEntry]


class CatalogSummary(BaseModel):
    total_objects: int
    sources: dict[str, int]
    fetched_at: datetime | None = None
    index: dict[str, Any] = Field(default_factory=dict)
    regimes: dict[str, int] = Field(default_factory=dict)


class PropagateRequest(BaseModel):
    norad_ids: list[int] = Field(..., min_length=1, max_length=500)
    start: datetime | None = None
    duration_hours: float = Field(24.0, gt=0, le=72)
    step_seconds: float = Field(60.0, gt=0, le=3600)
    frame: Frame = "ECI"

    @field_validator("norad_ids")
    @classmethod
    def unique_ids(cls, value: list[int]) -> list[int]:
        if len(value) != len(set(value)):
            raise ValueError("norad_ids must be unique")
        return value


class StateVector(BaseModel):
    norad_id: int
    name: str
    time: datetime
    position_km: list[float]
    velocity_km_s: list[float]
    latitude_deg: float | None = None
    longitude_deg: float | None = None
    altitude_km: float | None = None


class PropagationResponse(BaseModel):
    start: datetime
    end: datetime
    step_seconds: float
    frame: Frame
    times: list[datetime]
    objects: list[dict[str, Any]]
    samples: list[list[list[float]]]


class ConjunctionRequest(BaseModel):
    primary_ids: list[int] = Field(..., min_length=1, max_length=50)
    secondary_ids: list[int] = Field(default_factory=list, max_length=500)
    secondary_group: SourceGroup | None = None
    start: datetime | None = None
    duration_hours: float = Field(24.0, gt=0, le=72)
    coarse_step_seconds: float = Field(60.0, gt=0, le=600)
    fine_step_seconds: float = Field(1.0, gt=0, le=30)
    miss_threshold_km: float = Field(5.0, gt=0, le=100)
    max_results: int = Field(100, ge=1, le=500)
    covariance_sigma_km: float = Field(1.0, gt=0, le=100)
    hard_body_radius_km: float = Field(0.010, gt=0, le=1.0)

    @field_validator("primary_ids")
    @classmethod
    def unique_primary(cls, value: list[int]) -> list[int]:
        if len(value) != len(set(value)):
            raise ValueError("primary_ids must be unique")
        return value


class Conjunction(BaseModel):
    conjunction_id: str
    primary_norad_id: int
    primary_name: str
    secondary_norad_id: int
    secondary_name: str
    tca: datetime
    miss_distance_km: float
    relative_velocity_km_s: float
    probability_of_collision: float
    risk_level: RiskLevel
    risk_score: float
    primary_position_ecef_km: list[float]
    secondary_position_ecef_km: list[float]
    screening_window_hours: float
    covariance_sigma_km: float
    hard_body_radius_km: float
    # Geometry added in iteration 5.  Defaults keep reports persisted by older
    # versions loadable.
    relative_position_ecef_km: list[float] = Field(default_factory=list)
    relative_velocity_ecef_km_s: list[float] = Field(default_factory=list)
    b_plane_components_km: dict[str, float] = Field(default_factory=dict)


class ConjunctionResponse(BaseModel):
    generated_at: datetime
    request: ConjunctionRequest
    count: int
    conjunctions: list[Conjunction]


class Anomaly(BaseModel):
    norad_id: int
    name: str
    severity: RiskLevel
    score: float
    detected_at: datetime
    previous_epoch: datetime
    current_epoch: datetime
    delta_inclination_deg: float
    delta_sma_km: float
    delta_raan_deg: float
    delta_mean_motion_percent: float
    reasons: list[str]


class AnomalyResponse(BaseModel):
    generated_at: datetime
    compared_objects: int
    anomalies: list[Anomaly]


class AnomalyRequest(BaseModel):
    """Optional operator-tunable detection thresholds.

    An empty body preserves the conservative defaults used by the dashboard.
    """

    snapshot: datetime | None = None
    inclination_threshold_deg: float = Field(0.05, gt=0, le=10)
    sma_threshold_km: float = Field(1.0, gt=0, le=1000)
    raan_threshold_deg: float = Field(0.5, gt=0, le=180)
    mean_motion_threshold_percent: float = Field(0.05, gt=0, le=100)
    max_gap_hours: float = Field(12.0, gt=0, le=720)


class WatchlistCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    primary_ids: list[int] = Field(..., min_length=1, max_length=50)
    secondary_ids: list[int] = Field(default_factory=list, max_length=500)
    secondary_group: SourceGroup | None = None
    duration_hours: float = Field(24.0, gt=0, le=72)
    coarse_step_seconds: float = Field(60.0, gt=0, le=600)
    fine_step_seconds: float = Field(1.0, gt=0, le=30)
    miss_threshold_km: float = Field(5.0, gt=0, le=100)
    max_results: int = Field(100, ge=1, le=500)

    @field_validator("primary_ids")
    @classmethod
    def unique_primary(cls, value: list[int]) -> list[int]:
        if len(value) != len(set(value)):
            raise ValueError("primary_ids must be unique")
        return value


class Watchlist(WatchlistCreate):
    id: int
    created_at: datetime


class WatchlistSummary(BaseModel):
    id: int
    name: str
    primary_count: int
    secondary_count: int
    created_at: datetime


class CDMReport(BaseModel):
    cdm: dict[str, Any]
    conjunction: Conjunction


class HealthResponse(BaseModel):
    status: str
    version: str
    environment: str
    air_gapped: bool
    catalog_objects: int
    uptime_seconds: float
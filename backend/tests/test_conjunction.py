"""Tests for conjunction screening and risk classification."""
from __future__ import annotations

from datetime import datetime, timezone

from app.models.schemas import ConjunctionRequest
from app.services.conjunction import (
    ConjunctionScreener,
    classify_risk,
    collision_probability,
)


def test_collision_probability_bounds_and_monotonicity():
    near = collision_probability(0.1)
    far = collision_probability(5.0)
    assert 0.0 <= far < near <= 1.0
    assert collision_probability(0.0) > 0.0
    assert collision_probability(1.0, sigma_km=0.0) == 0.0


def test_risk_thresholds_match_operator_semantics():
    red, _ = classify_risk(3.0, 1e-12)
    amber, _ = classify_risk(10.0, 1e-12)
    green, _ = classify_risk(100.0, 1e-12)
    assert red == "red"
    assert amber == "amber"
    assert green == "green"


def test_screener_returns_serialisable_conjunctions(catalog):
    screener = ConjunctionScreener(catalog)
    request = ConjunctionRequest(
        primary_ids=[25544],
        secondary_ids=catalog.default_secondaries(30),
        start=datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc),
        duration_hours=2,
        coarse_step_seconds=60,
        fine_step_seconds=1,
        max_results=5,
    )
    conjunctions = screener.screen(request)
    assert isinstance(conjunctions, list)
    assert len(conjunctions) <= 5
    for conjunction in conjunctions:
        assert conjunction.miss_distance_km >= 0.0
        assert conjunction.relative_velocity_km_s >= 0.0
        assert 0.0 <= conjunction.probability_of_collision <= 1.0
        assert conjunction.risk_level in {"green", "amber", "red"}
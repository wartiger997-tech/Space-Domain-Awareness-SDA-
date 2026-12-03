"""Tests for SGP4 propagation and frame conversion."""
from __future__ import annotations

import math

import numpy as np

from app.services.catalog import parse_tle
from app.services.propagator import (
    datetime_to_jd,
    gmst_deg,
    propagate_entries,
    time_grid,
)

ISS_L1 = "1 25544U 98067A   24001.50000000  .00016717  00000-0  10270-3 0  9000"
ISS_L2 = "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537"


def _entry():
    return parse_tle(ISS_L1, ISS_L2, "active", "ISS")


def test_time_grid_is_inclusive_and_ordered():
    from datetime import datetime, timezone

    start = datetime(2024, 1, 1, tzinfo=timezone.utc)
    grid = time_grid(start, 1.0, 60.0)
    assert len(grid) == 61
    assert grid[0] == start
    assert grid[-1] - grid[0] == __import__("datetime").timedelta(hours=1)


def test_datetime_to_jd_roundtrip():
    from datetime import datetime, timezone

    dt = datetime(2024, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    whole, fraction = datetime_to_jd(dt)
    assert whole == 2460311
    assert math.isclose(fraction, 0.0, abs_tol=1e-9)


def test_gmst_is_bounded():
    assert 0.0 <= gmst_deg(2460310.5) < 360.0


def test_eci_propagation_is_finite_and_near_iss():
    from datetime import datetime, timezone

    entry = _entry()
    start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
    result = propagate_entries([entry], start, 0.1, 60.0, "ECI")
    assert result.positions.shape == (7, 1, 3)
    assert np.isfinite(result.positions).all()
    radius = np.linalg.norm(result.positions[:, 0, :], axis=1)
    assert np.all((6600 < radius) & (radius < 6900))
    speed = np.linalg.norm(result.velocities[:, 0, :], axis=1)
    assert np.all((7.5 < speed) & (speed < 7.8))


def test_ecef_and_geodetic_frames():
    from datetime import datetime, timezone

    entry = _entry()
    start = datetime(2024, 1, 1, 0, 0, tzinfo=timezone.utc)
    ecef = propagate_entries([entry], start, 0.01, 60.0, "ECEF")
    geo = propagate_entries([entry], start, 0.01, 60.0, "GEODETIC")
    assert np.isfinite(ecef.positions).all()
    assert np.isfinite(geo.geodetic).all()
    # ISS altitude is roughly 400 km; allow generous SGP4/TLE tolerance.
    assert np.all((300 < geo.geodetic[:, 0, 2]) & (geo.geodetic[:, 0, 2] < 500))
    assert np.all(np.abs(geo.geodetic[:, 0, 0]) <= 90.0)
    assert np.all(np.abs(geo.geodetic[:, 0, 1]) <= 180.0)
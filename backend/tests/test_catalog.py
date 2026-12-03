"""Unit tests for TLE parsing and catalogue indexing."""
from __future__ import annotations

from datetime import timezone

from app.services.catalog import parse_tle

ISS_L1 = "1 25544U 98067A   24001.50000000  .00016717  00000-0  10270-3 0  9000"
ISS_L2 = "2 25544  51.6416 247.4627 0006703 130.5360 325.0288 15.72125391563537"


def test_parse_iss_elements():
    entry = parse_tle(ISS_L1, ISS_L2, "active", "ISS (ZARYA)")
    assert entry.norad_id == 25544
    assert entry.name == "ISS (ZARYA)"
    assert entry.inclination_deg == 51.6416
    assert entry.raan_deg == 247.4627
    assert entry.eccentricity == 0.0006703
    assert entry.mean_motion_rev_day == 15.72125391
    assert entry.epoch.tzinfo is not None
    assert entry.epoch.utcoffset() == timezone.utc.utcoffset(None)
    assert 6500 < entry.semi_major_axis_km < 6800
    assert 300 < entry.perigee_km < 450


def test_bstar_implied_exponent():
    entry = parse_tle(ISS_L1, ISS_L2, "active")
    assert entry.bstar == 0.0001027


def test_negative_bstar_implied_exponent():
    line1 = "1 22824U 93061B   26337.26299528 -.00000049  00000+0 -15330-5 0  9992"
    entry = parse_tle(line1, ISS_L2, "active", "STELLA")
    assert entry.bstar < 0
    assert abs(entry.bstar - (-0.15330e-5)) < 1e-15


def test_catalogue_has_real_data(catalog):
    snapshot = catalog.load()
    assert snapshot.entries
    assert snapshot.sources["active"] > 1000
    assert snapshot.sources["starlink"] > 1000
    assert snapshot.sources["debris"] > 100
    assert 25544 in snapshot.by_id
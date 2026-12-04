"""SGP4 propagation with ECI / ECEF / geodetic output.

The implementation is vectorised with :class:`sgp4.api.SatrecArray` so that a
500-object, 72-hour screen can be produced in a fraction of a second while
 keeping the public API small and deterministic.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Sequence

import numpy as np
from sgp4.api import Satrec, SatrecArray

from app.config import get_settings
from app.models.schemas import CatalogEntry, Frame
from app.services.cache import TTLCache

MU_EARTH = 398600.4418
R_EARTH = 6378.137
F_EARTH = 1.0 / 298.257223563
E2_EARTH = F_EARTH * (2.0 - F_EARTH)
OMEGA_EARTH = 7.2921150e-5  # rad / s

# Repeated propagation of the same objects/window is common (dashboards,
# watchlists, consecutive screens).  Cache only large batches; small fine-pass
# groups are cheaper to recompute than to key and look up.
_CACHE_MIN_ENTRIES = 20
_propagation_cache: TTLCache[tuple, PropagationResult] | None = None


def _get_propagation_cache() -> TTLCache[tuple, PropagationResult]:
    global _propagation_cache
    if _propagation_cache is None:
        settings = get_settings()
        _propagation_cache = TTLCache[tuple, PropagationResult](
            max_size=settings.propagation_cache_size,
            ttl_seconds=settings.propagation_cache_ttl_seconds,
        )
    return _propagation_cache


def clear_propagation_cache() -> None:
    _get_propagation_cache().clear()


def propagation_cache_stats() -> dict:
    return _get_propagation_cache().stats()


@dataclass
class PropagationResult:
    start: datetime
    end: datetime
    step_seconds: float
    frame: Frame
    times: np.ndarray  # (nt,)
    norad_ids: list[int]
    names: list[str]
    # (nt, nsat, 3) in the requested frame
    positions: np.ndarray
    velocities: np.ndarray
    geodetic: np.ndarray  # (nt, nsat, 3) lat, lon, alt


def datetime_to_jd(dt: datetime) -> tuple[float, float]:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt = dt.astimezone(timezone.utc)
    jd = dt.timestamp() / 86400.0 + 2440587.5
    whole = math.floor(jd)
    return whole, jd - whole


def jd_to_datetime(jd: float) -> datetime:
    return datetime.fromtimestamp((jd - 2440587.5) * 86400.0, tz=timezone.utc)


def gmst_deg(jd: float) -> float:
    """Greenwich mean sidereal time in degrees (IAU 1982 approximation)."""
    t = (jd - 2451545.0) / 36525.0
    gmst = (
        280.46061837
        + 360.98564736629 * (jd - 2451545.0)
        + 0.000387933 * t * t
        - t * t * t / 38710000.0
    )
    return gmst % 360.0


def time_grid(start: datetime, duration_hours: float, step_seconds: float) -> list[datetime]:
    if start.tzinfo is None:
        start = start.replace(tzinfo=timezone.utc)
    count = int(math.floor(duration_hours * 3600.0 / step_seconds)) + 1
    return [start + timedelta(seconds=i * step_seconds) for i in range(count)]


def _to_ecef(teme_r: np.ndarray, teme_v: np.ndarray, jd: float) -> tuple[np.ndarray, np.ndarray]:
    """Rotate TEME (treated as ECI) into ECEF and add Earth-rotation velocity."""
    theta = math.radians(gmst_deg(jd))
    c, s = math.cos(theta), math.sin(theta)
    rot = np.array([[c, s, 0.0], [-s, c, 0.0], [0.0, 0.0, 1.0]])
    r_ecef = teme_r @ rot.T
    v_ecef = teme_v @ rot.T
    omega = np.array([0.0, 0.0, OMEGA_EARTH])
    v_ecef = v_ecef - np.cross(omega, r_ecef)
    return r_ecef, v_ecef


def _to_ecef_array(
    teme_r: np.ndarray, teme_v: np.ndarray, jd: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Vectorised ECEF rotation for a whole time grid.

    ``teme_r`` / ``teme_v`` are ``(nt, nsat, 3)`` and ``jd`` is ``(nt,)``.
    This replaces a Python loop over thousands of epochs and is the main
    reason a 500-object, 24-hour propagation stays sub-second.
    """
    theta = np.radians(gmst_deg(jd))
    c = np.cos(theta)[:, None]
    s = np.sin(theta)[:, None]
    x, y, z = teme_r[..., 0], teme_r[..., 1], teme_r[..., 2]
    r_ecef = np.stack([c * x + s * y, -s * x + c * y, z], axis=-1)
    vx, vy, vz = teme_v[..., 0], teme_v[..., 1], teme_v[..., 2]
    # v_ecef = R * v_teme - omega x r_ecef, with omega = (0, 0, w).
    v_ecef = np.stack(
        [
            c * vx + s * vy + OMEGA_EARTH * r_ecef[..., 1],
            -s * vx + c * vy - OMEGA_EARTH * r_ecef[..., 0],
            vz,
        ],
        axis=-1,
    )
    return r_ecef, v_ecef


def _to_geodetic(ecef: np.ndarray) -> np.ndarray:
    x, y, z = ecef[..., 0], ecef[..., 1], ecef[..., 2]
    lon = np.arctan2(y, x)
    p = np.hypot(x, y)
    lat = np.arctan2(z, p * (1.0 - E2_EARTH))
    for _ in range(6):
        sin_lat = np.sin(lat)
        n = R_EARTH / np.sqrt(1.0 - E2_EARTH * sin_lat * sin_lat)
        lat = np.arctan2(z + E2_EARTH * n * sin_lat, p)
    sin_lat = np.sin(lat)
    n = R_EARTH / np.sqrt(1.0 - E2_EARTH * sin_lat * sin_lat)
    alt = p / np.maximum(np.cos(lat), 1e-12) - n
    return np.stack([np.degrees(lat), np.degrees(lon), alt], axis=-1)


def _build_satrecs(entries: Sequence[CatalogEntry]) -> tuple[list[Satrec], list[int], list[str]]:
    sats: list[Satrec] = []
    ids: list[int] = []
    names: list[str] = []
    for entry in entries:
        try:
            sat = Satrec.twoline2rv(entry.line1, entry.line2)
        except (ValueError, IndexError):
            continue
        sats.append(sat)
        ids.append(entry.norad_id)
        names.append(entry.name)
    return sats, ids, names


def propagate_entries(
    entries: Sequence[CatalogEntry],
    start: datetime,
    duration_hours: float = 24.0,
    step_seconds: float = 60.0,
    frame: Frame = "ECI",
) -> PropagationResult:
    if not entries:
        raise ValueError("at least one catalogue entry is required")
    cache = _get_propagation_cache()
    cache_key: tuple | None = None
    if len(entries) >= _CACHE_MIN_ENTRIES:
        digest = hashlib.sha1(
            "|".join(f"{e.line1}{e.line2}" for e in entries).encode()
        ).hexdigest()
        cache_key = (
            len(entries),
            digest,
            start.isoformat(),
            float(duration_hours),
            float(step_seconds),
            frame,
        )
        cached = cache.get(cache_key)
        if cached is not None:
            return cached
    times = time_grid(start, duration_hours, step_seconds)
    sats, ids, names = _build_satrecs(entries)
    if not sats:
        raise ValueError("no valid SGP4 records could be built")

    jd0, fr0 = datetime_to_jd(start)
    jd = jd0 + fr0 + np.arange(len(times), dtype=float) * (step_seconds / 86400.0)
    fr = np.zeros(len(times), dtype=float)
    # Keep full precision by splitting each time into integer JD + fraction.
    jd_int = np.floor(jd)
    fr = jd - jd_int

    sat_array = SatrecArray(sats)
    e, r_teme, v_teme = sat_array.sgp4(jd_int, fr)
    # sgp4 returns (nsat, nt, 3)
    r_teme = np.transpose(r_teme, (1, 0, 2))
    v_teme = np.transpose(v_teme, (1, 0, 2))
    valid = (e == 0.0).T
    r_teme = np.where(valid[..., None], r_teme, np.nan)
    v_teme = np.where(valid[..., None], v_teme, np.nan)

    positions = r_teme
    velocities = v_teme
    geodetic = np.full((len(times), len(sats), 3), np.nan)
    if frame in {"ECEF", "GEODETIC"}:
        positions, velocities = _to_ecef_array(r_teme, v_teme, jd)
        if frame == "GEODETIC":
            geodetic = _to_geodetic(positions)
    else:
        # Callers may mutate the returned arrays; copy only in the ECI path.
        positions = r_teme.copy()
        velocities = v_teme.copy()

    result = PropagationResult(
        start=start,
        end=times[-1],
        step_seconds=step_seconds,
        frame=frame,
        times=times,
        norad_ids=ids,
        names=names,
        positions=positions,
        velocities=velocities,
        geodetic=geodetic,
    )
    if cache_key is not None:
        cache.set(cache_key, result)
    return result


def propagate_group(
    primary: CatalogEntry,
    secondaries: Sequence[CatalogEntry],
    center: datetime,
    half_window_seconds: float = 120.0,
    step_seconds: float = 1.0,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Propagate one primary against many secondaries in a single SGP4 call.

    Returns ``(times, positions, velocities)`` with shapes ``(nt,)`` and
    ``(nt, 1 + len(secondaries), 3)``.  Grouping candidates that share a coarse
    epoch removes most of the per-candidate SatrecArray setup cost.
    """
    if not secondaries:
        raise ValueError("at least one secondary is required")
    times = time_grid(
        center - timedelta(seconds=half_window_seconds),
        2.0 * half_window_seconds / 3600.0,
        step_seconds,
    )
    result = propagate_entries(
        [primary, *secondaries],
        times[0],
        2.0 * half_window_seconds / 3600.0,
        step_seconds,
        "ECEF",
    )
    return times, result.positions, result.velocities


def propagate_pair(
    primary: CatalogEntry,
    secondary: CatalogEntry,
    center: datetime,
    half_window_seconds: float = 120.0,
    step_seconds: float = 1.0,
) -> tuple[datetime, float, float, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Fine-grained propagation for one candidate pair.

    Returns ``(tca, miss_km, relative_speed_km_s, primary_ecef,
    secondary_ecef, primary_velocity_ecef, secondary_velocity_ecef)``.
    """
    times = time_grid(
        center - timedelta(seconds=half_window_seconds),
        2.0 * half_window_seconds / 3600.0,
        step_seconds,
    )
    result = propagate_entries([primary, secondary], times[0], 2.0 * half_window_seconds / 3600.0, step_seconds, "ECEF")
    p = result.positions[:, 0, :]
    s = result.positions[:, 1, :]
    delta = p - s
    dist = np.linalg.norm(delta, axis=1)
    idx = int(np.argmin(dist))
    rel_v = result.velocities[idx, 0, :] - result.velocities[idx, 1, :]
    return (
        times[idx],
        float(dist[idx]),
        float(np.linalg.norm(rel_v)),
        p[idx],
        s[idx],
        result.velocities[idx, 0, :],
        result.velocities[idx, 1, :],
    )


def orbital_elements(entry: CatalogEntry) -> dict[str, float]:
    n = entry.mean_motion_rev_day * 2.0 * math.pi / 86400.0
    a = (MU_EARTH / (n * n)) ** (1.0 / 3.0)
    return {
        "semi_major_axis_km": a,
        "eccentricity": entry.eccentricity,
        "inclination_deg": entry.inclination_deg,
        "raan_deg": entry.raan_deg,
        "period_minutes": 86400.0 / entry.mean_motion_rev_day / 60.0,
    }
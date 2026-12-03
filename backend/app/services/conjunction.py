"""Conjunction screening and simplified collision-probability estimation.

The screener uses a two-stage approach:

1. A coarse, vectorised SGP4 propagation on a regular time grid.
2. A per-epoch KD-tree nearest-neighbour search between every primary asset and
   the secondary (debris / foreign) population.
3. Fine-grained (1 Hz by default) re-propagation around each candidate TCA to
   obtain an accurate miss distance and relative velocity.

This keeps the search tractable for 500 secondaries and a 72-hour window while
still producing operationally meaningful conjunction data messages.
"""
from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Sequence

import numpy as np
from scipy.spatial import cKDTree

from app.models.schemas import CatalogEntry, Conjunction, ConjunctionRequest, RiskLevel
from app.services.catalog import Catalog
from app.services.propagator import propagate_entries, propagate_pair

DEFAULT_SIGMA_KM = 1.0
DEFAULT_HARD_BODY_KM = 0.010  # 10 m combined hard-body radius


def collision_probability(
    miss_distance_km: float,
    sigma_km: float = DEFAULT_SIGMA_KM,
    hard_body_km: float = DEFAULT_HARD_BODY_KM,
) -> float:
    """Simplified 2-D Gaussian Pc for a circular hard body.

    For a miss distance ``d`` much larger than the hard-body radius ``H`` the
    integral over the disk is well approximated by::

        Pc ~= exp(-d^2 / (2 sigma^2)) * (1 - exp(-H^2 / (2 sigma^2)))

    The result is clamped to [0, 1].  This is deliberately conservative and
    intended for screening, not for operational conjunction assessment.
    """
    if sigma_km <= 0:
        return 0.0
    d = max(float(miss_distance_km), 0.0)
    h = max(float(hard_body_km), 0.0)
    exponent = -(d * d) / (2.0 * sigma_km * sigma_km)
    body_factor = 1.0 - math.exp(-(h * h) / (2.0 * sigma_km * sigma_km))
    return float(min(1.0, max(0.0, math.exp(exponent) * body_factor)))


def classify_risk(miss_km: float, pc: float) -> tuple[RiskLevel, float]:
    pc_score = max(0.0, min(100.0, (math.log10(max(pc, 1e-15)) + 15.0) / 11.0 * 100.0))
    miss_score = max(0.0, min(100.0, (1.0 - min(miss_km, 5.0) / 5.0) * 100.0))
    score = max(pc_score, miss_score)
    if pc >= 1e-4 or miss_km < 5.0:
        level: RiskLevel = "red"
    elif pc >= 1e-6 or miss_km < 20.0:
        level = "amber"
    else:
        level = "green"
    return level, round(score, 2)


@dataclass
class _Candidate:
    primary_index: int
    secondary_index: int
    coarse_distance_km: float
    coarse_time_index: int


class ConjunctionScreener:
    def __init__(self, catalog: Catalog) -> None:
        self.catalog = catalog

    def screen(self, request: ConjunctionRequest) -> list[Conjunction]:
        snap = self.catalog.snapshot
        primaries = [snap.by_id[i] for i in request.primary_ids if i in snap.by_id]
        if not primaries:
            raise ValueError("none of the requested primary NORAD IDs exist in the catalogue")

        if request.secondary_ids:
            secondaries = [snap.by_id[i] for i in request.secondary_ids if i in snap.by_id]
        elif request.secondary_group:
            secondaries = [e for e in snap.entries if e.source == request.secondary_group]
        else:
            secondaries = [e for e in snap.entries if e.source in {"debris", "starlink"}]
        secondaries = secondaries[: (len(request.secondary_ids) if request.secondary_ids else 500)]
        if not secondaries:
            raise ValueError("no secondary objects available for screening")

        start = request.start or datetime.now(timezone.utc)
        if start.tzinfo is None:
            start = start.replace(tzinfo=timezone.utc)

        primary_result = propagate_entries(
            primaries, start, request.duration_hours, request.coarse_step_seconds, "ECEF"
        )
        secondary_result = propagate_entries(
            secondaries, start, request.duration_hours, request.coarse_step_seconds, "ECEF"
        )
        p_pos = primary_result.positions
        s_pos = secondary_result.positions
        times = primary_result.times

        candidates: list[_Candidate] = []
        n_primary, n_secondary = len(primaries), len(secondaries)
        best_dist = np.full((n_primary, n_secondary), np.inf)
        best_idx = np.full((n_primary, n_secondary), -1, dtype=int)
        best_time = np.zeros((n_primary, n_secondary), dtype=int)
        for ti in range(len(times)):
            tree = cKDTree(s_pos[ti])
            dist, idx = tree.query(p_pos[ti], k=1)
            for pi in range(n_primary):
                si = int(idx[pi])
                distance = float(dist[pi])
                if distance < best_dist[pi, si]:
                    best_dist[pi, si] = distance
                    best_idx[pi, si] = si
                    best_time[pi, si] = ti
        # A coarse sample can be hundreds of kilometres away from the true
        # minimum when the relative velocity is high.  Gate on the distance
        # travelled during one coarse step, then let the fine propagation
        # decide which candidates are real conjunctions.
        candidate_gate_km = max(
            request.miss_threshold_km * 2.0,
            10.0 * request.coarse_step_seconds,
        )
        for pi in range(n_primary):
            row = [
                (float(best_dist[pi, si]), si, int(best_time[pi, si]))
                for si in range(n_secondary)
                if best_idx[pi, si] >= 0
            ]
            row.sort(key=lambda item: item[0])
            selected = [item for item in row if item[0] <= candidate_gate_km]
            for distance, si, ti in selected[: request.max_results]:
                candidates.append(_Candidate(pi, si, distance, ti))

        candidates.sort(key=lambda c: c.coarse_distance_km)
        candidates = candidates[: max(request.max_results * 4, 50)]

        conjunctions: list[Conjunction] = []
        seen: set[tuple[int, int]] = set()
        for cand in candidates:
            key = (cand.primary_index, cand.secondary_index)
            if key in seen:
                continue
            seen.add(key)
            primary = primaries[cand.primary_index]
            secondary = secondaries[cand.secondary_index]
            coarse_center = times[cand.coarse_time_index]
            tca, miss, rel_v, p_ecef, s_ecef = propagate_pair(
                primary,
                secondary,
                coarse_center,
                half_window_seconds=min(300.0, max(60.0, request.coarse_step_seconds * 1.5)),
                step_seconds=request.fine_step_seconds,
            )
            pc = collision_probability(
                miss,
                sigma_km=request.covariance_sigma_km,
                hard_body_km=request.hard_body_radius_km,
            )
            level, score = classify_risk(miss, pc)
            conjunctions.append(
                Conjunction(
                    conjunction_id=self._make_id(primary.norad_id, secondary.norad_id, tca),
                    primary_norad_id=primary.norad_id,
                    primary_name=primary.name,
                    secondary_norad_id=secondary.norad_id,
                    secondary_name=secondary.name,
                    tca=tca,
                    miss_distance_km=round(miss, 6),
                    relative_velocity_km_s=round(rel_v, 6),
                    probability_of_collision=pc,
                    risk_level=level,
                    risk_score=score,
                    primary_position_ecef_km=[round(float(x), 6) for x in p_ecef],
                    secondary_position_ecef_km=[round(float(x), 6) for x in s_ecef],
                    screening_window_hours=request.duration_hours,
                    covariance_sigma_km=request.covariance_sigma_km,
                    hard_body_radius_km=request.hard_body_radius_km,
                )
            )
            if len(conjunctions) >= request.max_results:
                break

        conjunctions.sort(key=lambda c: (c.tca, c.miss_distance_km))
        return conjunctions

    @staticmethod
    def _make_id(primary: int, secondary: int, tca: datetime) -> str:
        raw = f"{primary}:{secondary}:{tca.isoformat()}"
        return "CDM-" + hashlib.sha1(raw.encode()).hexdigest()[:16].upper()


def summarize(conjunctions: Sequence[Conjunction]) -> dict[str, int]:
    out = {"green": 0, "amber": 0, "red": 0}
    for c in conjunctions:
        out[c.risk_level] += 1
    return out
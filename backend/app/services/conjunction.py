"""Conjunction screening and simplified collision-probability estimation.

The screener uses a two-stage approach:

1. A coarse, vectorised SGP4 propagation on a regular time grid.
2. A per-epoch nearest-neighbour search between every primary asset and the
   secondary (debris / foreign) population.
3. Fine-grained (1 Hz by default) re-propagation around each candidate TCA to
   obtain an accurate miss distance and relative velocity.

The coarse pass uses a vectorised brute-force distance matrix when the
primary/secondary product is small (the common case) and a KD-tree when the
secondary population is large.  Identical requests are served from a bounded
in-process TTL cache, which makes repeated operator refreshes effectively free.
"""
from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Sequence

import numpy as np
from scipy.spatial import cKDTree

from app.config import get_settings
from app.models.schemas import CatalogEntry, Conjunction, ConjunctionRequest, RiskLevel
from app.services.cache import TTLCache
from app.services.catalog import Catalog
from app.services.propagator import propagate_entries, propagate_group

DEFAULT_SIGMA_KM = 1.0
DEFAULT_HARD_BODY_KM = 0.010  # 10 m combined hard-body radius
CACHE_VERSION = "sda-screen-v5-1"
# Below this primary x secondary product the vectorised distance matrix beats
# rebuilding a KD-tree for every coarse epoch.
BRUTE_FORCE_LIMIT = 20_000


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


def b_plane_components(
    relative_position_km: Sequence[float],
    relative_velocity_km_s: Sequence[float],
) -> dict[str, float]:
    """Project the miss vector into the plane normal to the relative velocity.

    The returned components are an operator-friendly 2-D description of the
    encounter geometry (``e1``/``e2``) plus the radial/along-track/cross-track
    decomposition in the primary's local frame.
    """
    r = np.asarray(relative_position_km, dtype=float)
    v = np.asarray(relative_velocity_km_s, dtype=float)
    speed = float(np.linalg.norm(v))
    if speed <= 0.0 or r.size != 3:
        return {}
    vhat = v / speed
    # Pick a stable reference axis that is not parallel to vhat.
    ref = np.array([0.0, 0.0, 1.0]) if abs(vhat[2]) < 0.9 else np.array([1.0, 0.0, 0.0])
    e1 = np.cross(vhat, ref)
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(vhat, e1)
    radial = float(np.dot(r, vhat))
    along = float(np.dot(r, e1))
    cross = float(np.dot(r, e2))
    return {
        "e1_km": round(along, 6),
        "e2_km": round(cross, 6),
        "radial_km": round(radial, 6),
        "along_track_km": round(along, 6),
        "cross_track_km": round(cross, 6),
    }


@dataclass
class _Candidate:
    primary_index: int
    secondary_index: int
    coarse_distance_km: float
    coarse_time_index: int


class ConjunctionScreener:
    def __init__(self, catalog: Catalog, cache: TTLCache[str, list[Conjunction]] | None = None) -> None:
        self.catalog = catalog
        settings = get_settings()
        self.cache = cache or TTLCache[str, list[Conjunction]](
            max_size=settings.screen_cache_size,
            ttl_seconds=settings.screen_cache_ttl_seconds,
        )
        self.search_multiplier = max(1, min(16, int(settings.coarse_search_multiplier)))
        self.last_cache_hit = False

    def cache_key(self, request: ConjunctionRequest) -> str:
        payload = request.model_dump(mode="json")
        payload["start"] = (request.start or datetime.now(timezone.utc)).isoformat()
        payload["_cache_version"] = CACHE_VERSION
        payload["_catalogue"] = self.catalog.revision()
        payload["_search_multiplier"] = self.search_multiplier
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode()).hexdigest()

    def clear_cache(self) -> None:
        self.cache.clear()

    def screen(self, request: ConjunctionRequest) -> list[Conjunction]:
        key = self.cache_key(request)
        cached = self.cache.get(key)
        self.last_cache_hit = cached is not None
        if cached is not None:
            return cached

        conjunctions = self._screen_uncached(request)
        self.cache.set(key, conjunctions)
        self.last_cache_hit = False
        return conjunctions

    def _screen_uncached(self, request: ConjunctionRequest) -> list[Conjunction]:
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

        # The coarse pass only nominates candidates; the fine pass always uses
        # the requested resolution.  A wider search stride cuts SGP4 work by
        # ``search_multiplier`` while the gate below scales with the stride so
        # that fast-relative-velocity approaches are still nominated.
        search_step = request.coarse_step_seconds * self.search_multiplier

        primary_result = propagate_entries(
            primaries, start, request.duration_hours, search_step, "ECEF"
        )
        secondary_result = propagate_entries(
            secondaries, start, request.duration_hours, search_step, "ECEF"
        )
        p_pos = primary_result.positions
        s_pos = secondary_result.positions
        times = primary_result.times

        candidates: list[_Candidate] = []
        n_primary, n_secondary = len(primaries), len(secondaries)
        best_dist = np.full((n_primary, n_secondary), np.inf)
        best_idx = np.full((n_primary, n_secondary), -1, dtype=int)
        best_time = np.zeros((n_primary, n_secondary), dtype=int)
        if n_primary * n_secondary <= BRUTE_FORCE_LIMIT:
            for ti in range(len(times)):
                delta = s_pos[ti][None, :, :] - p_pos[ti][:, None, :]
                dist2 = np.einsum("ijk,ijk->ij", delta, delta)
                idx = np.argmin(dist2, axis=1)
                rows = np.arange(n_primary)
                # ``best_dist`` stores linear distance; compare squared values.
                improved = dist2[rows, idx] < best_dist[rows, idx] ** 2
                best_dist[rows[improved], idx[improved]] = np.sqrt(
                    dist2[rows[improved], idx[improved]]
                )
                best_idx[rows[improved], idx[improved]] = idx[improved]
                best_time[rows[improved], idx[improved]] = ti
        else:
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
            10.0 * search_step,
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
        half_window = min(3600.0, max(60.0, search_step * 1.5))
        # Candidates that share a primary and coarse epoch can be propagated in
        # one vectorised SGP4 call instead of one call per candidate.
        groups: dict[tuple[int, int], list[tuple[int, _Candidate]]] = {}
        for cand in candidates:
            pair = (cand.primary_index, cand.secondary_index)
            if pair in seen:
                continue
            seen.add(pair)
            groups.setdefault((cand.primary_index, cand.coarse_time_index), []).append(
                (cand.secondary_index, cand)
            )

        for (pi, ti), items in groups.items():
            primary = primaries[pi]
            group_secondaries = [secondaries[si] for si, _ in items]
            times_fine, positions, velocities = propagate_group(
                primary,
                group_secondaries,
                times[ti],
                half_window_seconds=half_window,
                step_seconds=request.fine_step_seconds,
            )
            for j, (si, _cand) in enumerate(items):
                secondary = secondaries[si]
                delta = positions[:, 0, :] - positions[:, j + 1, :]
                dist = np.linalg.norm(delta, axis=1)
                idx = int(np.argmin(dist))
                miss = float(dist[idx])
                rel_v_vec = velocities[idx, 0, :] - velocities[idx, j + 1, :]
                rel_v = float(np.linalg.norm(rel_v_vec))
                tca = times_fine[idx]
                p_ecef = positions[idx, 0, :]
                s_ecef = positions[idx, j + 1, :]
                p_vel = velocities[idx, 0, :]
                s_vel = velocities[idx, j + 1, :]
                pc = collision_probability(
                    miss,
                    sigma_km=request.covariance_sigma_km,
                    hard_body_km=request.hard_body_radius_km,
                )
                level, score = classify_risk(miss, pc)
                rel_pos = [round(float(x), 6) for x in (p_ecef - s_ecef)]
                rel_vel = [round(float(x), 6) for x in (p_vel - s_vel)]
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
                        relative_position_ecef_km=rel_pos,
                        relative_velocity_ecef_km_s=rel_vel,
                        b_plane_components_km=b_plane_components(rel_pos, rel_vel),
                    )
                )
                if len(conjunctions) >= request.max_results:
                    break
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
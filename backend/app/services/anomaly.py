"""Maneuver / anomaly detection from historical TLE comparisons.

The detector compares the current catalogue with the most recent on-disk
snapshot.  A snapshot is a JSON document produced by ``fetch_tle_catalog.py``
(or by the air-gap import tooling) containing the TLE lines and their epoch.

Detection is intentionally explainable: every flag carries the measured delta
and a human-readable reason, which is what an operator needs during a shift
handover.
"""
from __future__ import annotations

import json
import math
import threading
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from app.models.schemas import Anomaly, AnomalyRequest, CatalogEntry, RiskLevel
from app.services.catalog import MU_EARTH, R_EARTH, parse_tle

INC_THRESHOLD_DEG = 0.05
SMA_THRESHOLD_KM = 1.0
RAAN_THRESHOLD_DEG = 0.5
MEAN_MOTION_THRESHOLD_PERCENT = 0.05

_SNAPSHOT_CACHE: dict[tuple[str, int, int], list["Snapshot"]] = {}
_SNAPSHOT_CACHE_LOCK = threading.Lock()


def clear_snapshot_cache() -> None:
    """Drop the parsed-snapshot cache (used by tests and the refresh CLI)."""
    with _SNAPSHOT_CACHE_LOCK:
        _SNAPSHOT_CACHE.clear()


def _sma_km(entry: CatalogEntry) -> float:
    n = entry.mean_motion_rev_day * 2.0 * math.pi / 86400.0
    return (MU_EARTH / (n * n)) ** (1.0 / 3.0)


def _angle_delta(a: float, b: float) -> float:
    d = (a - b + 180.0) % 360.0 - 180.0
    return d


@dataclass
class Snapshot:
    timestamp: datetime
    path: Path
    entries: dict[int, CatalogEntry]


def load_snapshots(history_dir: Path) -> list[Snapshot]:
    snapshots: list[Snapshot] = []
    if not history_dir.exists():
        return snapshots
    for path in sorted(history_dir.glob("snapshot_*.json")):
        try:
            stat = path.stat()
        except OSError:
            continue
        cache_key = (str(path), stat.st_mtime_ns, stat.st_size)
        with _SNAPSHOT_CACHE_LOCK:
            cached = _SNAPSHOT_CACHE.get(cache_key)
        if cached is not None:
            snapshots.extend(cached)
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
            ts = datetime.fromisoformat(payload["timestamp"])
            entries: dict[int, CatalogEntry] = {}
            for item in payload.get("entries", []):
                try:
                    entry = parse_tle(
                        item["line1"],
                        item["line2"],
                        item.get("source", "history"),
                        item.get("name"),
                    )
                except (KeyError, TypeError, ValueError, IndexError):
                    continue
                entries[entry.norad_id] = entry
            if not entries:
                continue
            parsed = [Snapshot(ts, path, entries)]
            with _SNAPSHOT_CACHE_LOCK:
                _SNAPSHOT_CACHE[cache_key] = parsed
            snapshots.extend(parsed)
        except (OSError, KeyError, ValueError, json.JSONDecodeError):
            continue
    snapshots.sort(key=lambda s: s.timestamp)
    return snapshots


class AnomalyDetector:
    def __init__(self, history_dir: Path) -> None:
        self.history_dir = history_dir

    def latest_snapshot(self, before: datetime | None = None) -> Snapshot | None:
        snapshots = load_snapshots(self.history_dir)
        if not snapshots:
            return None
        if before is None:
            return snapshots[-1]
        eligible = [s for s in snapshots if s.timestamp <= before]
        return eligible[-1] if eligible else None

    def detect(
        self,
        current_entries: Sequence[CatalogEntry],
        snapshot: Snapshot | None = None,
        thresholds: AnomalyRequest | None = None,
    ) -> tuple[int, list[Anomaly]]:
        snap = snapshot or self.latest_snapshot(
            thresholds.snapshot if thresholds is not None else None
        )
        if snap is None:
            return len(current_entries), []
        inc_threshold = thresholds.inclination_threshold_deg if thresholds else INC_THRESHOLD_DEG
        sma_threshold = thresholds.sma_threshold_km if thresholds else SMA_THRESHOLD_KM
        raan_threshold = thresholds.raan_threshold_deg if thresholds else RAAN_THRESHOLD_DEG
        mm_threshold = (
            thresholds.mean_motion_threshold_percent if thresholds else MEAN_MOTION_THRESHOLD_PERCENT
        )
        max_gap = thresholds.max_gap_hours if thresholds else 12.0
        anomalies: list[Anomaly] = []
        compared = 0
        gap_hours = 0.0
        for entry in current_entries:
            previous = snap.entries.get(entry.norad_id)
            if previous is None:
                continue
            compared += 1
            gap_hours = abs((entry.epoch - previous.epoch).total_seconds()) / 3600.0
            d_inc = entry.inclination_deg - previous.inclination_deg
            d_sma = _sma_km(entry) - _sma_km(previous)
            d_raan = _angle_delta(entry.raan_deg, previous.raan_deg)
            d_mm = (
                (entry.mean_motion_rev_day - previous.mean_motion_rev_day)
                / previous.mean_motion_rev_day
                * 100.0
                if previous.mean_motion_rev_day
                else 0.0
            )
            reasons: list[str] = []
            score = 0.0
            if abs(d_inc) >= inc_threshold:
                reasons.append(f"Inclination changed by {d_inc:+.4f} deg")
                score += min(40.0, abs(d_inc) / inc_threshold * 10.0)
            if abs(d_sma) >= sma_threshold:
                reasons.append(f"Semi-major axis changed by {d_sma:+.3f} km")
                score += min(40.0, abs(d_sma) / sma_threshold * 10.0)
            if abs(d_raan) >= raan_threshold and gap_hours <= max_gap:
                reasons.append(f"RAAN changed by {d_raan:+.4f} deg in {gap_hours:.1f} h")
                score += min(20.0, abs(d_raan) / raan_threshold * 5.0)
            if abs(d_mm) >= mm_threshold:
                reasons.append(f"Mean motion changed by {d_mm:+.4f}%")
                score += min(20.0, abs(d_mm) / mm_threshold * 5.0)
            if not reasons:
                continue
            score = min(100.0, score)
            if score >= 70.0 or abs(d_sma) >= 5.0 or abs(d_inc) >= 0.2:
                severity: RiskLevel = "red"
            elif score >= 30.0:
                severity = "amber"
            else:
                severity = "green"
            anomalies.append(
                Anomaly(
                    norad_id=entry.norad_id,
                    name=entry.name,
                    severity=severity,
                    score=round(score, 2),
                    detected_at=datetime.now(timezone.utc),
                    previous_epoch=previous.epoch,
                    current_epoch=entry.epoch,
                    delta_inclination_deg=round(d_inc, 6),
                    delta_sma_km=round(d_sma, 6),
                    delta_raan_deg=round(d_raan, 6),
                    delta_mean_motion_percent=round(d_mm, 6),
                    reasons=reasons,
                )
            )
        anomalies.sort(key=lambda a: a.score, reverse=True)
        return compared, anomalies

def diff_catalog(
    current_entries: Sequence[CatalogEntry],
    baseline_entries: Sequence[CatalogEntry],
    limit: int = 200,
) -> dict:
    """Compare two catalogues by NORAD ID.

    Returns added/removed objects and mean-element drift for objects present in
    both.  This is the data an operator needs when a new TLE drop lands.
    """
    current = {entry.norad_id: entry for entry in current_entries}
    baseline = {entry.norad_id: entry for entry in baseline_entries}
    added_ids = sorted(set(current) - set(baseline))
    removed_ids = sorted(set(baseline) - set(current))
    common_ids = sorted(set(current) & set(baseline))

    def _brief(entry: CatalogEntry) -> dict:
        return {
            "norad_id": entry.norad_id,
            "name": entry.name,
            "source": entry.source,
            "epoch": entry.epoch.isoformat(),
            "inclination_deg": entry.inclination_deg,
            "mean_motion_rev_day": entry.mean_motion_rev_day,
        }

    changed: list[dict] = []
    for norad_id in common_ids:
        cur, base = current[norad_id], baseline[norad_id]
        d_inc = cur.inclination_deg - base.inclination_deg
        d_sma = _sma_km(cur) - _sma_km(base)
        d_mm = (
            (cur.mean_motion_rev_day - base.mean_motion_rev_day)
            / base.mean_motion_rev_day
            * 100.0
            if base.mean_motion_rev_day
            else 0.0
        )
        if abs(d_inc) < INC_THRESHOLD_DEG and abs(d_sma) < SMA_THRESHOLD_KM and abs(d_mm) < MEAN_MOTION_THRESHOLD_PERCENT:
            continue
        changed.append(
            {
                "norad_id": norad_id,
                "name": cur.name,
                "delta_inclination_deg": round(d_inc, 6),
                "delta_sma_km": round(d_sma, 6),
                "delta_mean_motion_percent": round(d_mm, 6),
            }
        )
    changed.sort(key=lambda item: abs(item["delta_sma_km"]), reverse=True)
    return {
        "compared": len(common_ids),
        "added_count": len(added_ids),
        "removed_count": len(removed_ids),
        "changed_count": len(changed),
        "added": [_brief(current[i]) for i in added_ids[:limit]],
        "removed": [_brief(baseline[i]) for i in removed_ids[:limit]],
        "changed": changed[:limit],
    }

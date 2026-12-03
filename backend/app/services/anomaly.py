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
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence

from app.models.schemas import Anomaly, CatalogEntry, RiskLevel
from app.services.catalog import MU_EARTH, R_EARTH, parse_tle

INC_THRESHOLD_DEG = 0.05
SMA_THRESHOLD_KM = 1.0
RAAN_THRESHOLD_DEG = 0.5
MEAN_MOTION_THRESHOLD_PERCENT = 0.05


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
            snapshots.append(Snapshot(ts, path, entries))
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
    ) -> tuple[int, list[Anomaly]]:
        snap = snapshot or self.latest_snapshot()
        if snap is None:
            return len(current_entries), []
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
            if abs(d_inc) >= INC_THRESHOLD_DEG:
                reasons.append(f"Inclination changed by {d_inc:+.4f} deg")
                score += min(40.0, abs(d_inc) / INC_THRESHOLD_DEG * 10.0)
            if abs(d_sma) >= SMA_THRESHOLD_KM:
                reasons.append(f"Semi-major axis changed by {d_sma:+.3f} km")
                score += min(40.0, abs(d_sma) / SMA_THRESHOLD_KM * 10.0)
            if abs(d_raan) >= RAAN_THRESHOLD_DEG and gap_hours <= 12.0:
                reasons.append(f"RAAN changed by {d_raan:+.4f} deg in {gap_hours:.1f} h")
                score += min(20.0, abs(d_raan) / RAAN_THRESHOLD_DEG * 5.0)
            if abs(d_mm) >= MEAN_MOTION_THRESHOLD_PERCENT:
                reasons.append(f"Mean motion changed by {d_mm:+.4f}%")
                score += min(20.0, abs(d_mm) / MEAN_MOTION_THRESHOLD_PERCENT * 5.0)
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
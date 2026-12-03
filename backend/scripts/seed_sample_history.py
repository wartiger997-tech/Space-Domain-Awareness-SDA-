#!/usr/bin/env python3
"""Create a deterministic sample history snapshot for the anomaly detector.

The TLE catalogue shipped with the repository is real CelesTrak data.  A real
historical archive is not redistributable in this repository, so this script
synthesises a *clearly labelled* six-hour-old snapshot by applying small,
explainable element changes to a handful of well-known objects.  Operators can
replace the file with a genuine snapshot produced by ``fetch_tle_catalog.py``.

Usage::

    python scripts/seed_sample_history.py
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "app" / "data" / "tle"

# NORAD ID -> (delta inclination deg, delta RAAN deg, mean-motion multiplier)
PERTURBATIONS: dict[int, tuple[float, float, float]] = {
    25544: (0.18, 0.0, 1.0),       # ISS: inclination raise
    20580: (0.0, 0.0, 0.9994),     # HST: small semi-major-axis / mean-motion shift
    44714: (0.0, 1.4, 1.0),        # representative Starlink: RAAN shift
    43013: (0.0, 0.0, 1.0008),     # Sentinel-2A: mean-motion shift
}


def _fmt(value: float, width: int, precision: int) -> str:
    return f"{value:{width}.{precision}f}"


def perturb(line1: str, line2: str, d_inc: float, d_raan: float, mm_scale: float) -> tuple[str, str]:
    inc = float(line2[8:16]) + d_inc
    raan = (float(line2[17:25]) + d_raan) % 360.0
    mm = float(line2[52:63]) * mm_scale
    new_line2 = line2[:8] + _fmt(inc, 8, 4) + line2[16:17] + _fmt(raan, 8, 4) + line2[25:52] + _fmt(mm, 11, 8) + line2[63:]
    return line1, new_line2


def main() -> int:
    timestamp = datetime.now(timezone.utc) - timedelta(hours=6)
    entries: list[dict[str, str]] = []
    for filename, source in (("active.tle", "active"), ("starlink.tle", "starlink"), ("debris.tle", "debris")):
        path = DATA_DIR / filename
        if not path.exists():
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        i = 0
        while i + 2 < len(lines):
            name, line1, line2 = lines[i].strip(), lines[i + 1], lines[i + 2]
            if line1.startswith("1 ") and line2.startswith("2 "):
                norad = int(line2[2:7])
                if norad in PERTURBATIONS:
                    d_inc, d_raan, scale = PERTURBATIONS[norad]
                    line1, line2 = perturb(line1, line2, d_inc, d_raan, scale)
                    print(f"perturbed {norad} {name}")
                entries.append({"name": name, "line1": line1, "line2": line2, "source": source})
                i += 3
            else:
                i += 1
    history = DATA_DIR / "history"
    history.mkdir(parents=True, exist_ok=True)
    path = history / f"snapshot_{timestamp.strftime('%Y%m%dT%H%M%SZ')}.json"
    payload = {
        "schema": "sda.tle.snapshot/1",
        "timestamp": timestamp.isoformat(),
        "producer": "seed_sample_history.py (synthetic sample)",
        "note": "Synthetic historical snapshot for demonstration; replace with real archive data.",
        "entries": entries,
    }
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {path} ({len(entries)} entries)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
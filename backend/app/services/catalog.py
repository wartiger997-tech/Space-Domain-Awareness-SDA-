"""TLE catalogue loading, parsing and in-memory indexing.

The catalogue is intentionally file-backed: once ``fetch_tle_catalog.py`` has
populated ``app/data/tle`` the service never touches the network.  This is what
makes the analyser safe to run inside an air-gapped enclave.
"""
from __future__ import annotations

import hashlib
import json
import math
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable, Sequence

from app.config import Settings, get_settings
from app.models.schemas import CatalogEntry, SourceGroup

MU_EARTH = 398600.4418  # km^3 / s^2
R_EARTH = 6378.137  # km (WGS-84 equatorial radius)

SOURCE_FILES: dict[str, SourceGroup] = {
    "active.tle": "active",
    "starlink.tle": "starlink",
    "debris.tle": "debris",
}

# A small, deterministic set of high-value assets used by the demo dashboard.
DEFAULT_PRIMARY_IDS: tuple[int, ...] = (
    25544,  # ISS (ZARYA)
    20580,  # HUBBLE SPACE TELESCOPE
    44714,  # STARLINK-1008 (representative operational asset)
    43013,  # SENTINEL-2A
    40697,  # NOAA 20
)


def parse_epoch(raw: str) -> datetime:
    """Parse a TLE epoch field (``YYDDD.dddddddd``) as UTC."""
    year = int(raw[0:2])
    year += 2000 if year < 57 else 1900
    day_of_year = float(raw[2:])
    start = datetime(year, 1, 1, tzinfo=timezone.utc)
    return start + timedelta(days=day_of_year - 1.0)


def parse_tle(line1: str, line2: str, source: SourceGroup, name: str | None = None) -> CatalogEntry:
    if len(line1) < 64 or len(line2) < 64:
        raise ValueError("TLE lines must be at least 64 characters")
    norad_id = int(line2[2:7])
    inclination = float(line2[8:16])
    raan = float(line2[17:25])
    eccentricity = float("0." + line2[26:33].strip())
    arg_perigee = float(line2[34:42])
    mean_anomaly = float(line2[43:51])
    mean_motion = float(line2[52:63])
    bstar_raw = line1[53:61].strip()
    bstar = 0.0
    if bstar_raw:
        # TLE bstar uses an implied exponent and may be negative, e.g.
        # "52056-3" -> 0.52056e-3 and "-15330-5" -> -0.15330e-5.
        sign = -1.0 if bstar_raw.startswith("-") else 1.0
        body = bstar_raw[1:] if bstar_raw.startswith(("-", "+")) else bstar_raw
        if "-" in body[1:]:
            mantissa, exponent = body.split("-", 1)
            bstar = sign * float("0." + mantissa) * 10 ** (-int(exponent))
        elif "+" in body[1:]:
            mantissa, exponent = body.split("+", 1)
            bstar = sign * float("0." + mantissa) * 10 ** (int(exponent))
        else:
            bstar = sign * float(body)

    n_rad_s = mean_motion * 2.0 * math.pi / 86400.0
    semi_major_axis = (MU_EARTH / (n_rad_s * n_rad_s)) ** (1.0 / 3.0)
    period_minutes = 86400.0 / mean_motion / 60.0

    return CatalogEntry(
        norad_id=norad_id,
        name=(name or line1[:24]).strip() or f"NORAD {norad_id}",
        source=source,
        line1=line1.rstrip(),
        line2=line2.rstrip(),
        epoch=parse_epoch(line1[18:32]),
        inclination_deg=inclination,
        raan_deg=raan,
        eccentricity=eccentricity,
        arg_perigee_deg=arg_perigee,
        mean_anomaly_deg=mean_anomaly,
        mean_motion_rev_day=mean_motion,
        bstar=bstar,
        semi_major_axis_km=semi_major_axis,
        apogee_km=semi_major_axis * (1.0 + eccentricity) - R_EARTH,
        perigee_km=semi_major_axis * (1.0 - eccentricity) - R_EARTH,
        period_minutes=period_minutes,
    )


def iter_tle_file(path: Path, source: SourceGroup) -> Iterable[CatalogEntry]:
    lines = [ln.rstrip("\n") for ln in path.read_text(encoding="utf-8", errors="replace").splitlines()]
    i = 0
    while i + 2 < len(lines):
        name = lines[i].strip()
        line1 = lines[i + 1]
        line2 = lines[i + 2]
        if line1.startswith("1 ") and line2.startswith("2 "):
            try:
                yield parse_tle(line1, line2, source, name)
            except (ValueError, IndexError):
                # Skip malformed records rather than taking down the catalogue.
                pass
            i += 3
        else:
            i += 1


@dataclass
class CatalogSnapshot:
    entries: list[CatalogEntry]
    by_id: dict[int, CatalogEntry]
    sources: dict[str, int]
    fetched_at: datetime | None
    index: dict


class Catalog:
    """Thread-safe, immutable snapshot of the on-disk TLE catalogue."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self._lock = threading.RLock()
        self._snapshot: CatalogSnapshot | None = None

    def load(self, force: bool = False) -> CatalogSnapshot:
        with self._lock:
            if self._snapshot is not None and not force:
                return self._snapshot
            entries: list[CatalogEntry] = []
            by_norad: dict[int, CatalogEntry] = {}
            source_priority = {"active": 0, "starlink": 1, "debris": 2}
            data_dir = self.settings.data_dir
            for filename, source in SOURCE_FILES.items():
                path = data_dir / filename
                if not path.exists():
                    continue
                for entry in iter_tle_file(path, source):
                    # The same NORAD ID can appear in more than one CelesTrak
                    # group (e.g. an active payload also listed by Starlink).
                    # Keep the most specific source and count it once.
                    existing = by_norad.get(entry.norad_id)
                    if existing is None or source_priority.get(entry.source, 0) > source_priority.get(
                        existing.source, 0
                    ):
                        by_norad[entry.norad_id] = entry
            entries = list(by_norad.values())
            sources: dict[str, int] = {}
            for entry in entries:
                sources[entry.source] = sources.get(entry.source, 0) + 1
            entries.sort(key=lambda e: e.norad_id)
            by_id = {e.norad_id: e for e in entries}
            index = self._read_index()
            fetched_at = None
            if index.get("fetched_at"):
                try:
                    fetched_at = datetime.fromisoformat(index["fetched_at"])
                except ValueError:
                    fetched_at = None
            if fetched_at is None and entries:
                fetched_at = datetime.fromtimestamp(data_dir.stat().st_mtime, tz=timezone.utc)
            self._snapshot = CatalogSnapshot(entries, by_id, sources, fetched_at, index)
            return self._snapshot

    def _read_index(self) -> dict:
        path = self.settings.data_dir / "catalog_index.json"
        if not path.exists():
            return {}
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    @property
    def snapshot(self) -> CatalogSnapshot:
        return self.load()

    def get(self, norad_id: int) -> CatalogEntry | None:
        return self.snapshot.by_id.get(norad_id)

    def get_many(self, norad_ids: Sequence[int]) -> list[CatalogEntry]:
        snap = self.snapshot
        return [snap.by_id[i] for i in norad_ids if i in snap.by_id]

    def filter(
        self,
        *,
        search: str | None = None,
        source: SourceGroup | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[int, list[CatalogEntry]]:
        snap = self.snapshot
        items = snap.entries
        if source:
            items = [e for e in items if e.source == source]
        if search:
            needle = search.upper()
            items = [e for e in items if needle in e.name.upper() or str(e.norad_id) == needle]
        total = len(items)
        return total, items[offset : offset + limit]

    def default_primaries(self) -> list[int]:
        snap = self.snapshot
        available = [i for i in DEFAULT_PRIMARY_IDS if i in snap.by_id]
        if available:
            return available
        return [e.norad_id for e in snap.entries[:5]]

    def default_secondaries(self, limit: int = 300) -> list[int]:
        snap = self.snapshot
        debris = [e.norad_id for e in snap.entries if e.source == "debris"]
        if len(debris) >= limit:
            return debris[:limit]
        rest = [e.norad_id for e in snap.entries if e.source != "debris"]
        return (debris + rest)[:limit]

    def fingerprint(self) -> str:
        snap = self.snapshot
        h = hashlib.sha256()
        for entry in snap.entries:
            h.update(entry.line1.encode())
            h.update(entry.line2.encode())
        return h.hexdigest()


_catalog: Catalog | None = None


def get_catalog() -> Catalog:
    global _catalog
    if _catalog is None:
        _catalog = Catalog()
    return _catalog
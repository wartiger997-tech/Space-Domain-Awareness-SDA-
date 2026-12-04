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
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from pathlib import Path
from typing import Iterable, Sequence

from app.config import Settings, get_settings
from app.models.schemas import CatalogEntry, OrbitRegime, SourceGroup

MU_EARTH = 398600.4418  # km^3 / s^2
R_EARTH = 6378.137  # km (WGS-84 equatorial radius)

SOURCE_FILES: dict[str, SourceGroup] = {
    "active.tle": "active",
    "starlink.tle": "starlink",
    "debris.tle": "debris",
}

# Parsed TLE records are a pure function of their two lines.  Sharing the parse
# cache across catalogue reloads makes repeated forced loads cheap while still
# re-reading the files (so a changed line produces a new key).
_PARSE_CACHE: OrderedDict[tuple[str, str], CatalogEntry] = OrderedDict()
_PARSE_CACHE_LOCK = threading.Lock()
_PARSE_CACHE_MAX = 65_536
_parse_hits = 0
_parse_misses = 0

# A small, deterministic set of high-value assets used by the demo dashboard.
DEFAULT_PRIMARY_IDS: tuple[int, ...] = (
    25544,  # ISS (ZARYA)
    20580,  # HUBBLE SPACE TELESCOPE
    44714,  # STARLINK-1008 (representative operational asset)
    43013,  # SENTINEL-2A
    40697,  # NOAA 20
)


@lru_cache(maxsize=65536)
def parse_epoch(raw: str) -> datetime:
    """Parse a TLE epoch field (``YYDDD.dddddddd``) as UTC."""
    year = int(raw[0:2])
    year += 2000 if year < 57 else 1900
    day_of_year = float(raw[2:])
    start = datetime(year, 1, 1, tzinfo=timezone.utc)
    return start + timedelta(days=day_of_year - 1.0)


def classify_orbit(entry: CatalogEntry) -> OrbitRegime:
    """Classify an object into a coarse orbit regime from mean elements."""
    if entry.eccentricity >= 0.25 or entry.apogee_km > 40_000:
        return "HEO"
    if 33_000 <= entry.semi_major_axis_km - R_EARTH <= 37_000 and entry.eccentricity < 0.02:
        return "GEO"
    if entry.apogee_km < 2_000:
        return "LEO"
    if entry.perigee_km < 35_000:
        return "MEO"
    return "unknown"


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

    entry = CatalogEntry(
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
    entry.orbit_regime = classify_orbit(entry)
    return entry


def parse_tle_cached(
    line1: str,
    line2: str,
    source: SourceGroup,
    name: str | None = None,
) -> CatalogEntry:
    """Parse a TLE, reusing a content-addressed cache across reloads."""
    global _parse_hits, _parse_misses
    key = (line1, line2)
    with _PARSE_CACHE_LOCK:
        entry = _PARSE_CACHE.get(key)
        if entry is not None:
            _PARSE_CACHE.move_to_end(key)
            _parse_hits += 1
        else:
            _parse_misses += 1
    if entry is None:
        entry = parse_tle(line1, line2, source, name)
        with _PARSE_CACHE_LOCK:
            _PARSE_CACHE[key] = entry
            while len(_PARSE_CACHE) > _PARSE_CACHE_MAX:
                _PARSE_CACHE.popitem(last=False)
    elif entry.source != source or (name and entry.name != name):
        entry = entry.model_copy(update={"source": source, "name": name or entry.name})
    return entry


def clear_parse_cache() -> None:
    global _parse_hits, _parse_misses
    with _PARSE_CACHE_LOCK:
        _PARSE_CACHE.clear()
        _parse_hits = 0
        _parse_misses = 0


def parse_cache_stats() -> dict:
    with _PARSE_CACHE_LOCK:
        total = _parse_hits + _parse_misses
        return {
            "entries": len(_PARSE_CACHE),
            "max_size": _PARSE_CACHE_MAX,
            "hits": _parse_hits,
            "misses": _parse_misses,
            "hit_rate": round(_parse_hits / total, 4) if total else 0.0,
        }


def iter_tle_file(
    path: Path,
    source: SourceGroup,
) -> Iterable[CatalogEntry]:
    lines = [ln.rstrip("\n") for ln in path.read_text(encoding="utf-8", errors="replace").splitlines()]
    i = 0
    while i + 2 < len(lines):
        name = lines[i].strip()
        line1 = lines[i + 1]
        line2 = lines[i + 2]
        if line1.startswith("1 ") and line2.startswith("2 "):
            try:
                yield parse_tle_cached(line1, line2, source, name)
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
        self._revision = 0
        self._fingerprint: str | None = None

    def load(self, force: bool = False) -> CatalogSnapshot:
        with self._lock:
            if self._snapshot is not None and not force:
                return self._snapshot
            self._revision += 1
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
            self._fingerprint = None
            return self._snapshot

    def revision(self) -> int:
        """Monotonic catalogue revision used to key derived caches."""
        self.load()
        return self._revision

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
        regime: OrbitRegime | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> tuple[int, list[CatalogEntry]]:
        snap = self.snapshot
        items = snap.entries
        if source:
            items = [e for e in items if e.source == source]
        if regime:
            items = [e for e in items if e.orbit_regime == regime]
        if search:
            needle = search.upper()
            items = [e for e in items if needle in e.name.upper() or str(e.norad_id) == needle]
        total = len(items)
        return total, items[offset : offset + limit]

    def regimes(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        for entry in self.snapshot.entries:
            counts[entry.orbit_regime] = counts.get(entry.orbit_regime, 0) + 1
        return counts

    def quality_report(self, max_age_days: int | None = None) -> dict:
        """Data-confidence report for the cached catalogue."""
        from datetime import datetime, timezone

        snap = self.snapshot
        threshold_days = max_age_days or self.settings.catalog_max_age_days
        now = datetime.now(timezone.utc)
        age_buckets = {"<1d": 0, "1-7d": 0, "7-14d": 0, ">14d": 0}
        stale = 0
        low_perigee = 0
        high_ecc = 0
        epochs: list[datetime] = []
        for entry in snap.entries:
            age_days = (now - entry.epoch).total_seconds() / 86400.0
            epochs.append(entry.epoch)
            if age_days < 1:
                age_buckets["<1d"] += 1
            elif age_days < 7:
                age_buckets["1-7d"] += 1
            elif age_days < 14:
                age_buckets["7-14d"] += 1
            else:
                age_buckets[">14d"] += 1
            if age_days > threshold_days:
                stale += 1
            if entry.perigee_km < 100.0:
                low_perigee += 1
            if entry.eccentricity >= 0.25:
                high_ecc += 1
        return {
            "total": len(snap.entries),
            "sources": snap.sources,
            "regimes": self.regimes(),
            "fingerprint": self.fingerprint()[:16],
            "fetched_at": snap.fetched_at.isoformat() if snap.fetched_at else None,
            "max_age_days": threshold_days,
            "stale_count": stale,
            "stale_percent": round(stale / len(snap.entries) * 100.0, 2) if snap.entries else 0.0,
            "age_buckets": age_buckets,
            "low_perigee_count": low_perigee,
            "high_eccentricity_count": high_ecc,
            "oldest_epoch": min(epochs).isoformat() if epochs else None,
            "newest_epoch": max(epochs).isoformat() if epochs else None,
        }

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
        if self._fingerprint is None:
            snap = self.snapshot
            h = hashlib.sha256()
            for entry in snap.entries:
                h.update(entry.line1.encode())
                h.update(entry.line2.encode())
            self._fingerprint = h.hexdigest()
        return self._fingerprint


_catalog: Catalog | None = None


def get_catalog() -> Catalog:
    global _catalog
    if _catalog is None:
        _catalog = Catalog()
    return _catalog
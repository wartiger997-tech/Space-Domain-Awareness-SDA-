#!/usr/bin/env python3
"""Download and cache the CelesTrak TLE catalogue for air-gapped operation.

The analyser never calls the network at runtime.  This script is the only
component that is allowed to do so, and it is normally run once while the
container image is being built (or by an operator with a temporary network
path).  The resulting files are plain text and can be reviewed, signed and
copied into an enclave.

Examples
--------
    # Download the full sample catalogue and write a history snapshot
    python -m app.scripts.fetch_tle_catalog --data-dir app/data/tle

    # Re-index files that are already present (no network access)
    python -m app.scripts.fetch_tle_catalog --offline

    # Download only the small subset used by the unit tests
    python -m app.scripts.fetch_tle_catalog --group active --limit 50
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterable

# CelesTrak's "debris" pseudo-group was retired; these are the three
# largest, well-documented debris clouds.  They are concatenated into the
# single ``debris.tle`` file consumed by the backend.
GROUPS: dict[str, list[str]] = {
    "active": ["active"],
    "starlink": ["starlink"],
    "debris": ["fengyun-1c-debris", "cosmos-2251-debris", "iridium-33-debris"],
}
BASE_URL = "https://celestrak.org/NORAD/elements/gp.php"
USER_AGENT = "SDA-Orbital-Conjunction-Analyzer/1.0 (air-gapped TLE cache)"


def _http_get(url: str, timeout: float, retries: int) -> str:
    last_error: Exception | None = None
    for attempt in range(1, retries + 1):
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                if response.status != 200:
                    raise RuntimeError(f"HTTP {response.status} for {url}")
                return response.read().decode("utf-8", errors="replace")
        except (urllib.error.URLError, TimeoutError, RuntimeError) as exc:
            last_error = exc
            if attempt < retries:
                delay = min(2 ** attempt, 30)
                print(f"  retry {attempt}/{retries - 1} in {delay}s: {exc}", file=sys.stderr)
                time.sleep(delay)
    raise RuntimeError(f"failed to download {url}: {last_error}")


def _atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            os.unlink(tmp_name)


def _normalise(text: str) -> str:
    """Return TLE text with LF endings and no trailing blank records."""
    lines = [line.rstrip("\r") for line in text.splitlines()]
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines) + ("\n" if lines else "")


def download_group(group: str, limit: int | None, timeout: float, retries: int) -> str:
    chunks: list[str] = []
    for remote in GROUPS[group]:
        url = f"{BASE_URL}?GROUP={remote}&FORMAT=tle"
        print(f"GET {url}")
        text = _normalise(_http_get(url, timeout, retries))
        if limit is not None:
            # Keep whole three-line records.
            lines = text.splitlines()
            keep = min(len(lines), limit * 3)
            text = "\n".join(lines[:keep]) + "\n"
        chunks.append(text)
    return "\n".join(chunk for chunk in chunks if chunk.strip())


def parse_records(text: str) -> list[dict[str, str]]:
    """Extract the fields needed by the history snapshot."""
    lines = text.splitlines()
    records: list[dict[str, str]] = []
    i = 0
    while i + 2 < len(lines):
        name, line1, line2 = lines[i].strip(), lines[i + 1], lines[i + 2]
        if line1.startswith("1 ") and line2.startswith("2 "):
            records.append({"name": name, "line1": line1, "line2": line2})
            i += 3
        else:
            i += 1
    return records


def write_snapshot(data_dir: Path, timestamp: datetime, records: Iterable[dict[str, str]]) -> Path:
    history = data_dir / "history"
    history.mkdir(parents=True, exist_ok=True)
    path = history / f"snapshot_{timestamp.strftime('%Y%m%dT%H%M%SZ')}.json"
    payload = {
        "schema": "sda.tle.snapshot/1",
        "timestamp": timestamp.isoformat(),
        "producer": "fetch_tle_catalog.py",
        "entries": list(records),
    }
    _atomic_write(path, json.dumps(payload, indent=2) + "\n")
    return path


def build_index(data_dir: Path, fetched_at: datetime, files: dict[str, int]) -> dict:
    index = {
        "schema": "sda.tle.index/1",
        "fetched_at": fetched_at.isoformat(),
        "producer": "fetch_tle_catalog.py",
        "files": {
            name: {
                "objects": count,
                "sha256": hashlib.sha256((data_dir / name).read_bytes()).hexdigest(),
            }
            for name, count in files.items()
        },
        "total_objects": sum(files.values()),
    }
    _atomic_write(data_dir / "catalog_index.json", json.dumps(index, indent=2) + "\n")
    return index


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, default=Path(__file__).resolve().parents[1] / "data" / "tle")
    parser.add_argument("--offline", action="store_true", help="index existing files without network access")
    parser.add_argument("--group", choices=sorted(GROUPS), action="append", help="limit download to one or more groups")
    parser.add_argument("--limit", type=int, help="maximum objects per group (useful for tests)")
    parser.add_argument("--timeout", type=float, default=60.0)
    parser.add_argument("--retries", type=int, default=4)
    parser.add_argument("--no-snapshot", action="store_true", help="do not write a history snapshot")
    args = parser.parse_args(argv)

    data_dir: Path = args.data_dir
    data_dir.mkdir(parents=True, exist_ok=True)
    groups = args.group or sorted(GROUPS)
    fetched_at = datetime.now(timezone.utc)
    files: dict[str, int] = {}
    all_records: list[dict[str, str]] = []

    for group in groups:
        target = data_dir / f"{group}.tle"
        if args.offline:
            if not target.exists():
                print(f"missing {target}", file=sys.stderr)
                return 2
            text = target.read_text(encoding="utf-8", errors="replace")
            print(f"offline {target.name}: {len(text.splitlines()) // 3} objects")
        else:
            text = download_group(group, args.limit, args.timeout, args.retries)
            _atomic_write(target, text)
            print(f"wrote {target.name}: {len(text.splitlines()) // 3} objects")
        records = parse_records(text)
        files[target.name] = len(records)
        if group != "debris" or not args.offline:
            all_records.extend(records)

    # The debris file is a concatenation of three clouds; keep one snapshot
    # record per object regardless of source file.
    if args.offline:
        all_records = []
        for name in files:
            all_records.extend(parse_records((data_dir / name).read_text(encoding="utf-8", errors="replace")))

    index = build_index(data_dir, fetched_at, files)
    print(f"index: {index['total_objects']} objects, fetched_at={index['fetched_at']}")
    if not args.no_snapshot and all_records:
        snapshot = write_snapshot(data_dir, fetched_at, all_records)
        print(f"snapshot: {snapshot}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
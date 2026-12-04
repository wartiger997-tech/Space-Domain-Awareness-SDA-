#!/usr/bin/env python3
"""Run reproducible in-process benchmarks for the SDA backend.

The script deliberately uses only the project's runtime dependencies.  It writes
a machine-readable JSON report and prints a Markdown table.

Examples::

    PYTHONPATH=. python scripts/run_benchmarks.py
    PYTHONPATH=. python scripts/run_benchmarks.py --quick
    PYTHONPATH=. python scripts/run_benchmarks.py --iterations 5 --output bench.json
"""
from __future__ import annotations

import argparse
import gc
import json
import platform
import statistics
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import numpy as np  # noqa: E402
import scipy  # noqa: E402
import sgp4  # noqa: E402

from app.models.schemas import ConjunctionRequest  # noqa: E402
from app.services.anomaly import AnomalyDetector  # noqa: E402
from app.services.catalog import clear_parse_cache, get_catalog, parse_cache_stats  # noqa: E402
from app.services.conjunction import ConjunctionScreener  # noqa: E402
from app.services.propagator import (  # noqa: E402
    clear_propagation_cache,
    propagation_cache_stats,
)
from app.services.reports import render_pdf  # noqa: E402


def _measure(
    fn: Callable[[], Any],
    iterations: int,
    before: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    durations: list[float] = []
    result: Any = None
    for _ in range(iterations):
        gc.collect()
        if before is not None:
            before()
        started = time.perf_counter()
        result = fn()
        durations.append(time.perf_counter() - started)
    ordered = sorted(durations)
    return {
        "iterations": iterations,
        "min_ms": round(ordered[0] * 1000.0, 3),
        "median_ms": round(statistics.median(ordered) * 1000.0, 3),
        "p95_ms": round(ordered[min(len(ordered) - 1, int(len(ordered) * 0.95))] * 1000.0, 3),
        "max_ms": round(ordered[-1] * 1000.0, 3),
        "result": result,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--iterations", type=int, default=3)
    parser.add_argument("--quick", action="store_true", help="smaller objects/windows for a fast smoke run")
    parser.add_argument("--output", type=Path, default=BACKEND_ROOT / "benchmark-results.json")
    parser.add_argument("--markdown", type=Path, default=None, help="also write a Markdown table")
    parser.add_argument(
        "--no-cache",
        action="store_true",
        help="clear the screening cache before every iteration (cold-cache numbers)",
    )
    args = parser.parse_args(argv)

    iterations = max(1, args.iterations)
    catalog = get_catalog()
    snapshot = catalog.load()
    detector = AnomalyDetector(catalog.settings.history_dir)
    screener = ConjunctionScreener(catalog)

    primary_ids = [25544, 20580, 43013, 40697, 44714]
    primary_entries = [snapshot.by_id[i] for i in primary_ids if i in snapshot.by_id]
    secondary_ids = catalog.default_secondaries(500 if not args.quick else 100)
    secondary_entries = catalog.get_many(secondary_ids)
    duration = 2.0 if args.quick else 24.0
    coarse_step = 60.0 if args.quick else 30.0

    screening_request = ConjunctionRequest(
        primary_ids=[entry.norad_id for entry in primary_entries],
        secondary_ids=secondary_ids,
        start=datetime.now(timezone.utc),
        duration_hours=duration,
        coarse_step_seconds=coarse_step,
        fine_step_seconds=1.0,
        max_results=20 if args.quick else 100,
    )

    cases: list[tuple[str, Callable[[], Any], Callable[[], Any] | None]] = [
        ("catalog_load_forced", lambda: catalog.load(force=True), clear_parse_cache if args.no_cache else None),
        (
            "propagate_100_objects_24h_60s",
            lambda: __import__("app.services.propagator", fromlist=["propagate_entries"]).propagate_entries(
                primary_entries[:100], datetime.now(timezone.utc), 24.0, 60.0, "ECI"
            ),
            None,
        ),
        (
            "propagate_500_objects_24h_60s",
            lambda: __import__("app.services.propagator", fromlist=["propagate_entries"]).propagate_entries(
                secondary_entries, datetime.now(timezone.utc), 24.0, 60.0, "ECEF"
            ),
            None,
        ),
        ("anomaly_detect", lambda: detector.detect(snapshot.entries), None),
        (
            "conjunction_screen",
            lambda: screener.screen(screening_request),
            (lambda: (screener.clear_cache(), clear_propagation_cache(), clear_parse_cache()))
            if args.no_cache
            else None,
        ),
    ]

    results: dict[str, Any] = {}
    conjunctions = None
    for name, fn, before in cases:
        measured = _measure(fn, iterations, before)
        if name == "conjunction_screen":
            conjunctions = measured["result"]
        results[name] = {key: value for key, value in measured.items() if key != "result"}
        print(f"{name}: median {results[name]['median_ms']:.1f} ms")

    if conjunctions:
        pdf_case = _measure(lambda: render_pdf(conjunctions[0]), iterations)
        results["render_cdm_pdf"] = {key: value for key, value in pdf_case.items() if key != "result"}
        print(f"render_cdm_pdf: median {results['render_cdm_pdf']['median_ms']:.1f} ms")

    report = {
        "schema": "sda.benchmark/1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
            "numpy": np.__version__,
            "scipy": scipy.__version__,
            "sgp4": getattr(sgp4, "__version__", "unknown"),
            "cpu_count": __import__("os").cpu_count(),
        },
        "catalogue": {
            "objects": len(snapshot.entries),
            "sources": snapshot.sources,
            "fetched_at": snapshot.fetched_at.isoformat() if snapshot.fetched_at else None,
        },
        "iterations": iterations,
        "quick": args.quick,
        "screen_cache": screener.cache.stats(),
        "propagation_cache": propagation_cache_stats(),
        "parse_cache": parse_cache_stats(),
        "results": results,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(f"wrote {args.output}")

    if args.markdown:
        lines = ["| benchmark | median ms | p95 ms | max ms |", "| --- | ---: | ---: | ---: |"]
        for name, item in results.items():
            lines.append(f"| `{name}` | {item['median_ms']:.1f} | {item['p95_ms']:.1f} | {item['max_ms']:.1f} |")
        args.markdown.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"wrote {args.markdown}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
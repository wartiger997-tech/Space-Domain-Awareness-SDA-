#!/usr/bin/env python3
"""HTTP load generator for the SDA backend.

The default workload is intentionally small enough to run against a local
Docker Compose stack while still exercising the expensive endpoints.  It uses
only ``httpx`` (already a project dependency) and writes a JSON report.

Examples::

    python scripts/load_test.py --base-url http://localhost:8000
    python scripts/load_test.py --concurrency 16 --requests 200
    python scripts/load_test.py --base-url http://localhost:8000 --json load.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import platform
import random
import statistics
import time
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]

WORKLOAD: list[dict[str, Any]] = [
    {"name": "health", "method": "GET", "path": "/api/health"},
    {"name": "catalog_summary", "method": "GET", "path": "/api/catalog/summary"},
    {"name": "catalog_page", "method": "GET", "path": "/api/catalog?page=1&page_size=50"},
    {
        "name": "propagate_small",
        "method": "POST",
        "path": "/api/propagate",
        "json": {
            "norad_ids": [25544, 20580],
            "duration_hours": 1,
            "step_seconds": 60,
            "frame": "ECI",
        },
    },
    {
        "name": "screen_small",
        "method": "POST",
        "path": "/api/conjunctions/screen",
        "json": {
            "primary_ids": [25544],
            "secondary_group": "debris",
            "duration_hours": 2,
            "coarse_step_seconds": 60,
            "fine_step_seconds": 1,
            "max_results": 5,
        },
    },
    {"name": "anomaly_detect", "method": "POST", "path": "/api/anomalies/detect"},
    {"name": "metrics", "method": "GET", "path": "/api/metrics"},
]


def _percentile(values: list[float], fraction: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(len(ordered) * fraction) - 1))
    return round(ordered[index], 3)


async def _worker(
    client: httpx.AsyncClient,
    name: str,
    queue: asyncio.Queue[dict[str, Any] | None],
    results: list[dict[str, Any]],
    timeout: float,
) -> None:
    while True:
        item = await queue.get()
        if item is None:
            queue.task_done()
            return
        started = time.perf_counter()
        status = 0
        error: str | None = None
        try:
            response = await client.request(
                item["method"],
                item["path"],
                json=item.get("json"),
                timeout=timeout,
            )
            status = response.status_code
        except Exception as exc:  # noqa: BLE001 - load generator must keep going
            error = f"{type(exc).__name__}: {exc}"
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        results.append(
            {
                "name": item["name"],
                "status": status,
                "elapsed_ms": elapsed_ms,
                "error": error,
            }
        )
        queue.task_done()


async def run(args: argparse.Namespace) -> dict[str, Any]:
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
    for index in range(args.requests):
        item = dict(WORKLOAD[index % len(WORKLOAD)])
        if args.randomize:
            item = dict(random.choice(WORKLOAD))
        queue.put_nowait(item)

    results: list[dict[str, Any]] = []
    limits = httpx.Limits(max_connections=args.concurrency, max_keepalive_connections=args.concurrency)
    async with httpx.AsyncClient(base_url=args.base_url, limits=limits) as client:
        workers = [
            asyncio.create_task(_worker(client, "load", queue, results, args.timeout))
            for _ in range(args.concurrency)
        ]
        started = time.perf_counter()
        await queue.join()
        for _ in workers:
            queue.put_nowait(None)
        await asyncio.gather(*workers)
        wall_seconds = time.perf_counter() - started

    by_name: dict[str, list[float]] = {}
    statuses: Counter[str] = Counter()
    errors: Counter[str] = Counter()
    for item in results:
        by_name.setdefault(item["name"], []).append(item["elapsed_ms"])
        statuses[str(item["status"])] += 1
        if item["error"]:
            errors[item["error"]] += 1

    per_case = {}
    for name, values in by_name.items():
        per_case[name] = {
            "count": len(values),
            "p50_ms": _percentile(values, 0.50),
            "p95_ms": _percentile(values, 0.95),
            "p99_ms": _percentile(values, 0.99),
            "max_ms": round(max(values), 3),
            "mean_ms": round(statistics.fmean(values), 3),
        }

    return {
        "schema": "sda.loadtest/1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "base_url": args.base_url,
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
        "config": {
            "concurrency": args.concurrency,
            "requests": args.requests,
            "timeout_seconds": args.timeout,
            "randomize": args.randomize,
        },
        "wall_seconds": round(wall_seconds, 3),
        "throughput_rps": round(len(results) / wall_seconds, 2) if wall_seconds else 0.0,
        "status_counts": dict(statuses),
        "errors": dict(errors),
        "latency_ms": {
            "p50": _percentile([item["elapsed_ms"] for item in results], 0.50),
            "p95": _percentile([item["elapsed_ms"] for item in results], 0.95),
            "p99": _percentile([item["elapsed_ms"] for item in results], 0.99),
            "max": round(max((item["elapsed_ms"] for item in results), default=0.0), 3),
        },
        "per_case": per_case,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--requests", type=int, default=80)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--randomize", action="store_true")
    parser.add_argument("--json", type=Path, default=BACKEND_ROOT / "loadtest-results.json")
    args = parser.parse_args(argv)

    report = asyncio.run(run(args))
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(
        f"requests={report['status_counts']} "
        f"throughput={report['throughput_rps']:.1f} rps "
        f"p95={report['latency_ms']['p95']:.1f} ms "
        f"p99={report['latency_ms']['p99']:.1f} ms"
    )
    print(f"wrote {args.json}")
    return 0 if not report["errors"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
#!/usr/bin/env python3
"""Soak/endurance test with SLO checks.

Runs the standard load workload in repeated batches for a target duration and
evaluates simple service-level objectives:

* error rate below ``--max-error-rate`` (default 1%)
* p95 latency below ``--max-p95-ms`` (default 1500 ms)
* no single batch with a 5xx response

The report is JSON so it can be archived as release evidence.

Examples::

    python scripts/soak_test.py --base-url http://localhost:8000 --duration 300
    python scripts/soak_test.py --duration 60 --concurrency 16 --max-p95-ms 800
"""
from __future__ import annotations

import argparse
import asyncio
import json
import platform
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BACKEND_ROOT = Path(__file__).resolve().parents[1]
import sys

if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

import load_test  # noqa: E402  (scripts/ is on sys.path when run directly)


def _aggregate(batches: list[dict[str, Any]]) -> dict[str, Any]:
    total = sum(batch["config"]["requests"] for batch in batches)
    errors = sum(sum(batch["errors"].values()) for batch in batches)
    statuses: dict[str, int] = {}
    for batch in batches:
        for status, count in batch["status_counts"].items():
            statuses[status] = statuses.get(status, 0) + count
    p95_values = sorted(batch["latency_ms"]["p95"] for batch in batches)
    return {
        "batches": len(batches),
        "requests": total,
        "errors": errors,
        "status_counts": statuses,
        "throughput_rps": round(
            sum(batch["throughput_rps"] for batch in batches) / max(1, len(batches)), 2
        ),
        "p95_ms_max": max((batch["latency_ms"]["p95"] for batch in batches), default=0.0),
        "p95_ms_median": p95_values[len(p95_values) // 2] if p95_values else 0.0,
        "p99_ms_max": max((batch["latency_ms"]["p99"] for batch in batches), default=0.0),
    }


async def run(args: argparse.Namespace) -> dict[str, Any]:
    batches: list[dict[str, Any]] = []
    started = time.monotonic()
    while time.monotonic() - started < args.duration:
        batch_args = argparse.Namespace(
            base_url=args.base_url,
            concurrency=args.concurrency,
            requests=args.batch_requests,
            timeout=args.timeout,
            randomize=args.randomize,
        )
        batch = await load_test.run(batch_args)
        batches.append(batch)
        print(
            f"batch {len(batches)}: requests={batch['config']['requests']} "
            f"status={batch['status_counts']} p95={batch['latency_ms']['p95']:.1f} ms"
        )
    summary = _aggregate(batches)
    error_rate = summary["errors"] / summary["requests"] if summary["requests"] else 0.0
    checks = {
        "error_rate_ok": error_rate <= args.max_error_rate,
        "p95_ok": summary["p95_ms_max"] <= args.max_p95_ms,
        "no_5xx": "500" not in summary["status_counts"],
    }
    return {
        "schema": "sda.soak/1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "base_url": args.base_url,
        "duration_seconds": round(time.monotonic() - started, 2),
        "environment": {
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
        "config": vars(args),
        "summary": summary,
        "error_rate": round(error_rate, 6),
        "checks": checks,
        "passed": all(checks.values()),
        "batches": batches,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://localhost:8000")
    parser.add_argument("--duration", type=float, default=300.0, help="total soak duration in seconds")
    parser.add_argument("--batch-requests", type=int, default=80)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--timeout", type=float, default=120.0)
    parser.add_argument("--randomize", action="store_true")
    parser.add_argument("--max-error-rate", type=float, default=0.01)
    parser.add_argument("--max-p95-ms", type=float, default=1500.0)
    parser.add_argument("--json", type=Path, default=BACKEND_ROOT / "soak-results.json")
    args = parser.parse_args(argv)

    report = asyncio.run(run(args))
    args.json.parent.mkdir(parents=True, exist_ok=True)
    args.json.write_text(json.dumps(report, indent=2, default=str) + "\n", encoding="utf-8")
    summary = report["summary"]
    print(
        f"requests={summary['requests']} errors={summary['errors']} "
        f"throughput={summary['throughput_rps']:.1f} rps "
        f"p95_max={summary['p95_ms_max']:.1f} ms"
    )
    print(f"checks={report['checks']} passed={report['passed']}")
    print(f"wrote {args.json}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
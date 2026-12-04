"""Lightweight in-process metrics and audit logging.

These are intentionally dependency-free so the service remains runnable in an
air-gapped image without an OpenTelemetry collector.  The metrics snapshot is
exposed at ``/api/metrics`` and can be scraped or converted to Prometheus text
by an external sidecar.
"""
from __future__ import annotations

import json
import threading
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


class Metrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._started = time.time()
        self._requests = 0
        self._errors = 0
        self._events: dict[str, int] = defaultdict(int)
        self._latencies: dict[str, list[float]] = defaultdict(list)
        self._tenants: dict[str, int] = defaultdict(int)

    def observe(self, path: str, elapsed_ms: float, status: int) -> None:
        with self._lock:
            self._requests += 1
            if status >= 500:
                self._errors += 1
            self._latencies[path].append(elapsed_ms)
            # Keep a bounded reservoir per route.
            if len(self._latencies[path]) > 1000:
                self._latencies[path] = self._latencies[path][-1000:]

    def increment(self, event: str, amount: int = 1) -> None:
        with self._lock:
            self._events[event] += amount

    def observe_tenant(self, tenant: str, amount: int = 1) -> None:
        with self._lock:
            self._tenants[tenant] += amount

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            routes = {}
            for path, values in self._latencies.items():
                if not values:
                    continue
                ordered = sorted(values)
                routes[path] = {
                    "count": len(values),
                    "p50_ms": round(ordered[len(ordered) // 2], 3),
                    "p95_ms": round(ordered[int(len(ordered) * 0.95) - 1] if len(ordered) > 1 else ordered[0], 3),
                    "p99_ms": round(ordered[int(len(ordered) * 0.99) - 1] if len(ordered) > 1 else ordered[0], 3),
                    "max_ms": round(ordered[-1], 3),
                }
            return {
                "uptime_seconds": round(time.time() - self._started, 3),
                "requests": self._requests,
                "server_errors": self._errors,
                "events": dict(self._events),
                "tenants": dict(self._tenants),
                "routes": routes,
            }


class AuditLog:
    def __init__(self, path: Path | None) -> None:
        self.path = path if path and str(path).strip() else None
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.path is not None

    def log(self, event: str, request_id: str, **details: Any) -> None:
        if self.path is None:
            return
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "event": event,
            "request_id": request_id,
            **details,
        }
        line = json.dumps(record, default=str, separators=(",", ":")) + "\n"
        with self._lock:
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                with self.path.open("a", encoding="utf-8") as handle:
                    handle.write(line)
            except OSError:
                # Audit logging must never take down the API.
                pass
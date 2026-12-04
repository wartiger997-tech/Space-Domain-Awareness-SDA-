"""Bounded TTL cache used for idempotent screening requests.

Screening is deterministic for a fixed catalogue and request, so an identical
request issued twice within the TTL can reuse the previous result.  The cache is
strictly in-process (no external dependency), bounded by entry count and
expiry, and safe for concurrent use from the thread pool.
"""
from __future__ import annotations

import threading
import time
from collections import OrderedDict
from typing import Any, Generic, Hashable, TypeVar

K = TypeVar("K", bound=Hashable)
V = TypeVar("V")


class TTLCache(Generic[K, V]):
    """A small thread-safe LRU cache with per-entry expiry."""

    def __init__(self, max_size: int = 32, ttl_seconds: float = 300.0) -> None:
        self.max_size = max(0, int(max_size))
        self.ttl_seconds = max(0.0, float(ttl_seconds))
        self._lock = threading.Lock()
        self._items: OrderedDict[K, tuple[float, V]] = OrderedDict()
        self.hits = 0
        self.misses = 0
        self.evictions = 0

    @property
    def enabled(self) -> bool:
        return self.max_size > 0 and self.ttl_seconds > 0.0

    def get(self, key: K) -> V | None:
        if not self.enabled:
            return None
        now = time.monotonic()
        with self._lock:
            item = self._items.get(key)
            if item is None:
                self.misses += 1
                return None
            expires_at, value = item
            if expires_at <= now:
                del self._items[key]
                self.misses += 1
                return None
            self._items.move_to_end(key)
            self.hits += 1
            return value

    def set(self, key: K, value: V) -> None:
        if not self.enabled:
            return
        now = time.monotonic()
        with self._lock:
            self._items[key] = (now + self.ttl_seconds, value)
            self._items.move_to_end(key)
            while len(self._items) > self.max_size:
                self._items.popitem(last=False)
                self.evictions += 1

    def clear(self) -> None:
        with self._lock:
            self._items.clear()

    def stats(self) -> dict[str, Any]:
        with self._lock:
            total = self.hits + self.misses
            return {
                "enabled": self.enabled,
                "entries": len(self._items),
                "max_size": self.max_size,
                "ttl_seconds": self.ttl_seconds,
                "hits": self.hits,
                "misses": self.misses,
                "evictions": self.evictions,
                "hit_rate": round(self.hits / total, 4) if total else 0.0,
            }
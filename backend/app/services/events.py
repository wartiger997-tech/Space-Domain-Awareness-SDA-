"""In-process publish/subscribe with a bounded replay buffer.

The publisher is called from worker threads (FastAPI runs sync routes in a
thread pool), so delivery is marshalled onto the event loop with
``call_soon_threadsafe``.  Subscribers that cannot keep up are dropped rather
than blocking a screening request.

Every published event receives a monotonically increasing id and is kept in a
bounded history.  A reconnecting client can send ``Last-Event-ID`` (or
``?last_event_id=``) to replay missed events without missing a beat.
"""
from __future__ import annotations

import asyncio
import threading
from collections import deque
from typing import Any


class EventHistory:
    """Thread-safe ring buffer of the most recent events."""

    def __init__(self, max_events: int = 200) -> None:
        self.max_events = max(1, int(max_events))
        self._lock = threading.Lock()
        self._items: deque[dict[str, Any]] = deque(maxlen=self.max_events)
        self._next_id = 1

    def append(self, event: str, data: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            payload = {"id": self._next_id, "event": event, "data": data}
            self._next_id += 1
            self._items.append(payload)
            return payload

    def since(self, last_id: int) -> list[dict[str, Any]]:
        with self._lock:
            return [item for item in self._items if item["id"] > last_id]

    def latest_id(self) -> int:
        with self._lock:
            return self._next_id - 1

    def stats(self) -> dict[str, Any]:
        with self._lock:
            return {
                "events": len(self._items),
                "max_events": self.max_events,
                "latest_id": self._next_id - 1,
            }


def subscribe(state: Any, last_id: int = 0) -> tuple[asyncio.Queue[dict[str, Any]], list[dict[str, Any]]]:
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
    state.event_queues.add(queue)
    history: EventHistory | None = getattr(state, "event_history", None)
    replay = history.since(last_id) if history is not None else []
    return queue, replay


def unsubscribe(state: Any, queue: asyncio.Queue[dict[str, Any]]) -> None:
    state.event_queues.discard(queue)


def publish(state: Any, event: str, data: dict[str, Any]) -> int:
    loop = getattr(state, "event_loop", None)
    queues = list(getattr(state, "event_queues", ()))
    history: EventHistory | None = getattr(state, "event_history", None)
    payload = history.append(event, data) if history is not None else {"event": event, "data": data}
    if loop is None:
        return 0
    delivered = 0
    for queue in queues:
        try:
            loop.call_soon_threadsafe(queue.put_nowait, payload)
            delivered += 1
        except RuntimeError:  # loop closed during shutdown
            continue
    return delivered
"""SQLite persistence for screening history, anomalies and report archives.

The database is optional: when ``SDA_DATABASE_PATH`` is empty or cannot be
opened, the service keeps operating with in-memory state only.  This keeps the
air-gapped image usable on a strictly read-only filesystem while still allowing
a durable deployment when a writable volume is mounted.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

from app.models.schemas import AnomalyResponse, Conjunction, ConjunctionResponse

SCHEMA = """
CREATE TABLE IF NOT EXISTS screenings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generated_at TEXT NOT NULL,
    request_json TEXT NOT NULL,
    result_count INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS conjunctions (
    conjunction_id TEXT PRIMARY KEY,
    screening_id INTEGER,
    data_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS anomalies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    generated_at TEXT NOT NULL,
    compared_objects INTEGER NOT NULL,
    data_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reports (
    conjunction_id TEXT NOT NULL,
    format TEXT NOT NULL,
    content BLOB NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (conjunction_id, format)
);
CREATE TABLE IF NOT EXISTS watchlists (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    primary_ids_json TEXT NOT NULL,
    secondary_ids_json TEXT NOT NULL,
    secondary_group TEXT,
    duration_hours REAL NOT NULL,
    coarse_step_seconds REAL NOT NULL,
    fine_step_seconds REAL NOT NULL,
    miss_threshold_km REAL NOT NULL,
    max_results INTEGER NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_conjunctions_screening
    ON conjunctions(screening_id);
CREATE INDEX IF NOT EXISTS idx_screenings_created
    ON screenings(created_at);
CREATE INDEX IF NOT EXISTS idx_watchlists_created
    ON watchlists(created_at);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class Database:
    """Small, dependency-free persistence layer."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        if path is None or not str(path).strip():
            return
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(path), check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
            self._conn.executescript(SCHEMA)
            self._conn.commit()
        except (OSError, sqlite3.Error):
            self._conn = None

    @property
    def enabled(self) -> bool:
        return self._conn is not None

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None

    def save_screening(self, response: ConjunctionResponse) -> int | None:
        if self._conn is None:
            return None
        payload = response.model_dump(mode="json")
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO screenings(generated_at, request_json, result_count, created_at) "
                "VALUES (?, ?, ?, ?)",
                (
                    response.generated_at.isoformat(),
                    json.dumps(payload.get("request", {})),
                    response.count,
                    _now(),
                ),
            )
            screening_id = int(cursor.lastrowid or 0)
            for conjunction in response.conjunctions:
                self._conn.execute(
                    "INSERT OR REPLACE INTO conjunctions"
                    "(conjunction_id, screening_id, data_json, created_at) VALUES (?, ?, ?, ?)",
                    (
                        conjunction.conjunction_id,
                        screening_id,
                        json.dumps(conjunction.model_dump(mode="json")),
                        _now(),
                    ),
                )
            self._conn.commit()
            return screening_id

    def save_anomalies(self, response: AnomalyResponse) -> int | None:
        if self._conn is None:
            return None
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO anomalies(generated_at, compared_objects, data_json, created_at) "
                "VALUES (?, ?, ?, ?)",
                (
                    response.generated_at.isoformat(),
                    response.compared_objects,
                    json.dumps(response.model_dump(mode="json")),
                    _now(),
                ),
            )
            self._conn.commit()
            return int(cursor.lastrowid or 0)

    def save_report(self, conjunction_id: str, fmt: str, content: bytes) -> None:
        if self._conn is None:
            return
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO reports(conjunction_id, format, content, created_at) "
                "VALUES (?, ?, ?, ?)",
                (conjunction_id, fmt, content, _now()),
            )
            self._conn.commit()

    def list_screenings(self, limit: int = 20) -> list[dict[str, Any]]:
        if self._conn is None:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, generated_at, result_count, created_at FROM screenings "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]

    def get_screening(self, screening_id: int) -> dict[str, Any] | None:
        if self._conn is None:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM screenings WHERE id = ?", (screening_id,)
            ).fetchone()
            if row is None:
                return None
            conjunctions = self._conn.execute(
                "SELECT data_json FROM conjunctions WHERE screening_id = ? ORDER BY conjunction_id",
                (screening_id,),
            ).fetchall()
        return {
            "id": row["id"],
            "generated_at": row["generated_at"],
            "request": json.loads(row["request_json"]),
            "count": row["result_count"],
            "conjunctions": [json.loads(item["data_json"]) for item in conjunctions],
        }

    def list_conjunctions(self, limit: int = 100) -> list[dict[str, Any]]:
        if self._conn is None:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT data_json FROM conjunctions ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [json.loads(row["data_json"]) for row in rows]

    def get_conjunction(self, conjunction_id: str) -> Conjunction | None:
        if self._conn is None:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT data_json FROM conjunctions WHERE conjunction_id = ?",
                (conjunction_id,),
            ).fetchone()
        if row is None:
            return None
        return Conjunction.model_validate(json.loads(row["data_json"]))

    def get_report(self, conjunction_id: str, fmt: str) -> bytes | None:
        if self._conn is None:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT content FROM reports WHERE conjunction_id = ? AND format = ?",
                (conjunction_id, fmt),
            ).fetchone()
        return bytes(row["content"]) if row is not None else None

    def stats(self) -> dict[str, Any]:
        if self._conn is None:
            return {"enabled": False}
        with self._lock:
            counts = {}
            for table in ("screenings", "conjunctions", "anomalies", "reports", "watchlists"):
                counts[table] = int(
                    self._conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                )
        return {"enabled": True, "path": str(self.path), "counts": counts}

    # ------------------------------------------------------------------
    # Watchlists (operator-managed screening presets)
    # ------------------------------------------------------------------
    def save_watchlist(self, payload: dict[str, Any]) -> int | None:
        if self._conn is None:
            return None
        with self._lock:
            cursor = self._conn.execute(
                "INSERT INTO watchlists(name, primary_ids_json, secondary_ids_json, "
                "secondary_group, duration_hours, coarse_step_seconds, fine_step_seconds, "
                "miss_threshold_km, max_results, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    payload["name"],
                    json.dumps(payload["primary_ids"]),
                    json.dumps(payload.get("secondary_ids", [])),
                    payload.get("secondary_group"),
                    payload.get("duration_hours", 24.0),
                    payload.get("coarse_step_seconds", 60.0),
                    payload.get("fine_step_seconds", 1.0),
                    payload.get("miss_threshold_km", 5.0),
                    payload.get("max_results", 100),
                    _now(),
                ),
            )
            self._conn.commit()
            return int(cursor.lastrowid or 0)

    def list_watchlists(self, limit: int = 100) -> list[dict[str, Any]]:
        if self._conn is None:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM watchlists ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [self._watchlist_row(row) for row in rows]

    def get_watchlist(self, watchlist_id: int) -> dict[str, Any] | None:
        if self._conn is None:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM watchlists WHERE id = ?", (watchlist_id,)
            ).fetchone()
        return self._watchlist_row(row) if row is not None else None

    def delete_watchlist(self, watchlist_id: int) -> bool:
        if self._conn is None:
            return False
        with self._lock:
            cursor = self._conn.execute(
                "DELETE FROM watchlists WHERE id = ?", (watchlist_id,)
            )
            self._conn.commit()
            return cursor.rowcount > 0

    def count_watchlists(self) -> int:
        if self._conn is None:
            return 0
        with self._lock:
            return int(
                self._conn.execute("SELECT COUNT(*) FROM watchlists").fetchone()[0]
            )

    @staticmethod
    def _watchlist_row(row: sqlite3.Row) -> dict[str, Any]:
        return {
            "id": row["id"],
            "name": row["name"],
            "primary_ids": json.loads(row["primary_ids_json"]),
            "secondary_ids": json.loads(row["secondary_ids_json"]),
            "secondary_group": row["secondary_group"],
            "duration_hours": row["duration_hours"],
            "coarse_step_seconds": row["coarse_step_seconds"],
            "fine_step_seconds": row["fine_step_seconds"],
            "miss_threshold_km": row["miss_threshold_km"],
            "max_results": row["max_results"],
            "created_at": row["created_at"],
        }

    def list_anomalies(self, limit: int = 20) -> list[dict[str, Any]]:
        if self._conn is None:
            return []
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, generated_at, compared_objects, created_at FROM anomalies "
                "ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [dict(row) for row in rows]


def load_conjunctions(db: Database, ids: Sequence[int]) -> list[Conjunction]:
    out: list[Conjunction] = []
    for norad_id in ids:
        conjunction = db.get_conjunction(str(norad_id))
        if conjunction is not None:
            out.append(conjunction)
    return out
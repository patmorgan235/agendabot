"""Remembers which meeting days have a forum post, and which messages make it up."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field
from typing import Protocol


@dataclass
class DayState:
    day_key: str  # "2026-12-08"
    thread_id: int
    title: str
    message_ids: list[int] = field(default_factory=list)  # message 1 is the thread's starter message
    message_hashes: list[str] = field(default_factory=list)  # content hash per message, to skip no-op edits
    meeting_keys: list[str] = field(default_factory=list)
    fingerprint: str = ""


class StateStore(Protocol):
    def get(self, day_key: str) -> DayState | None: ...
    def put(self, state: DayState) -> None: ...
    def delete(self, day_key: str) -> None: ...
    def days_from(self, day_key: str) -> list[DayState]:
        """States for days on or after day_key, earliest first."""
        ...


class MemoryStore:
    def __init__(self) -> None:
        self._data: dict[str, DayState] = {}

    def get(self, day_key: str) -> DayState | None:
        s = self._data.get(day_key)
        return DayState(**json.loads(json.dumps(asdict(s)))) if s else None

    def put(self, state: DayState) -> None:
        self._data[state.day_key] = DayState(**json.loads(json.dumps(asdict(state))))

    def delete(self, day_key: str) -> None:
        self._data.pop(day_key, None)

    def days_from(self, day_key: str) -> list[DayState]:
        return [self.get(k) for k in sorted(self._data) if k >= day_key]  # type: ignore[misc]


class SqliteStore:
    def __init__(self, path: str) -> None:
        self._db = sqlite3.connect(path)
        self._db.execute(
            "CREATE TABLE IF NOT EXISTS days (day_key TEXT PRIMARY KEY, data TEXT NOT NULL)"
        )
        self._db.commit()

    def get(self, day_key: str) -> DayState | None:
        row = self._db.execute("SELECT data FROM days WHERE day_key = ?", (day_key,)).fetchone()
        return DayState(**json.loads(row[0])) if row else None

    def put(self, state: DayState) -> None:
        self._db.execute(
            "INSERT INTO days (day_key, data) VALUES (?, ?) "
            "ON CONFLICT(day_key) DO UPDATE SET data = excluded.data",
            (state.day_key, json.dumps(asdict(state))),
        )
        self._db.commit()

    def delete(self, day_key: str) -> None:
        self._db.execute("DELETE FROM days WHERE day_key = ?", (day_key,))
        self._db.commit()

    def days_from(self, day_key: str) -> list[DayState]:
        rows = self._db.execute(
            "SELECT data FROM days WHERE day_key >= ? ORDER BY day_key", (day_key,)
        ).fetchall()
        return [DayState(**json.loads(r[0])) for r in rows]

    def close(self) -> None:
        self._db.close()

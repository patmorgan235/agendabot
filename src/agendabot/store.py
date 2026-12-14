"""Remembers which meeting days have a forum post, and which messages make it up.

Backends: SqliteStore (local runs), TableStore in azure_tables.py (Azure), MemoryStore (tests, dry run).
The interface is async because the Azure backend makes network calls.
"""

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

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, data: str) -> DayState:
        return cls(**json.loads(data))


class StateStore(Protocol):
    async def get(self, day_key: str) -> DayState | None: ...
    async def put(self, state: DayState) -> None: ...
    async def delete(self, day_key: str) -> None: ...
    async def days_from(self, day_key: str) -> list[DayState]:
        """States for days on or after day_key, earliest first."""
        ...

    async def close(self) -> None: ...


class MemoryStore:
    def __init__(self) -> None:
        self._data: dict[str, str] = {}

    async def get(self, day_key: str) -> DayState | None:
        raw = self._data.get(day_key)
        return DayState.from_json(raw) if raw else None

    async def put(self, state: DayState) -> None:
        self._data[state.day_key] = state.to_json()

    async def delete(self, day_key: str) -> None:
        self._data.pop(day_key, None)

    async def days_from(self, day_key: str) -> list[DayState]:
        return [DayState.from_json(self._data[k]) for k in sorted(self._data) if k >= day_key]

    async def close(self) -> None:
        pass


class SqliteStore:
    """Local file. Queries are tiny, so they run inline rather than in a thread."""

    def __init__(self, path: str) -> None:
        self._db = sqlite3.connect(path)
        self._db.execute("CREATE TABLE IF NOT EXISTS days (day_key TEXT PRIMARY KEY, data TEXT NOT NULL)")
        self._db.commit()

    async def get(self, day_key: str) -> DayState | None:
        row = self._db.execute("SELECT data FROM days WHERE day_key = ?", (day_key,)).fetchone()
        return DayState.from_json(row[0]) if row else None

    async def put(self, state: DayState) -> None:
        self._db.execute(
            "INSERT INTO days (day_key, data) VALUES (?, ?) ON CONFLICT(day_key) DO UPDATE SET data = excluded.data",
            (state.day_key, state.to_json()),
        )
        self._db.commit()

    async def delete(self, day_key: str) -> None:
        self._db.execute("DELETE FROM days WHERE day_key = ?", (day_key,))
        self._db.commit()

    async def days_from(self, day_key: str) -> list[DayState]:
        rows = self._db.execute("SELECT data FROM days WHERE day_key >= ? ORDER BY day_key", (day_key,)).fetchall()
        return [DayState.from_json(r[0]) for r in rows]

    async def close(self) -> None:
        self._db.close()

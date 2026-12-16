"""Per-server settings, and which meeting days have a forum post in each server.

Backends: SqliteStore (local runs), TableStore in azure_tables.py (Azure), MemoryStore (tests, dry run).
The interface is async because the Azure backend makes network calls.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import asdict, dataclass, field
from typing import Protocol

DEFAULT_TAG = "DART"


@dataclass
class GuildSettings:
    """What a server chose with /agenda setup."""

    guild_id: int
    forum_channel_id: int
    mention_role_id: int | None = None
    include_quorum_notices: bool = False
    tag_name: str = DEFAULT_TAG
    public_comment_role_id: int | None = None  # pinged, with @here, by the meeting-day reminder

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, data: str) -> GuildSettings:
        return cls(**json.loads(data))


@dataclass
class DayState:
    """The forum post for one meeting day in one server."""

    day_key: str  # "2026-12-08"
    thread_id: int
    title: str
    message_ids: list[int] = field(default_factory=list)  # message 1 is the thread's starter message
    message_hashes: list[str] = field(default_factory=list)  # content hash per message, to skip no-op edits
    meeting_keys: list[str] = field(default_factory=list)
    fingerprint: str = ""
    # When the public comment reminder stops being worth sending: the start of the day's last
    # meeting that takes public comment (ISO). None if no meeting that day takes public comment.
    remind_until: str | None = None
    reminder_sent: bool = False

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    @classmethod
    def from_json(cls, data: str) -> DayState:
        return cls(**json.loads(data))


class StateStore(Protocol):
    async def get_settings(self, guild_id: int) -> GuildSettings | None: ...
    async def put_settings(self, settings: GuildSettings) -> None: ...
    async def all_settings(self) -> list[GuildSettings]: ...

    async def get_day(self, guild_id: int, day_key: str) -> DayState | None: ...
    async def put_day(self, guild_id: int, state: DayState) -> None: ...
    async def days_from(self, guild_id: int, day_key: str) -> list[DayState]:
        """A server's posted days on or after day_key, earliest first."""
        ...

    async def clear_days(self, guild_id: int) -> None:
        """Forget a server's posted days, so the next poll posts them again (after a channel move)."""
        ...

    async def delete_guild(self, guild_id: int) -> None:
        """Remove a server's settings and posted days."""
        ...

    async def close(self) -> None: ...


class MemoryStore:
    def __init__(self) -> None:
        self._settings: dict[int, str] = {}
        self._days: dict[tuple[int, str], str] = {}

    async def get_settings(self, guild_id):
        raw = self._settings.get(guild_id)
        return GuildSettings.from_json(raw) if raw else None

    async def put_settings(self, settings):
        self._settings[settings.guild_id] = settings.to_json()

    async def all_settings(self):
        return [GuildSettings.from_json(self._settings[g]) for g in sorted(self._settings)]

    async def get_day(self, guild_id, day_key):
        raw = self._days.get((guild_id, day_key))
        return DayState.from_json(raw) if raw else None

    async def put_day(self, guild_id, state):
        self._days[(guild_id, state.day_key)] = state.to_json()

    async def days_from(self, guild_id, day_key):
        keys = sorted(k for g, k in self._days if g == guild_id and k >= day_key)
        return [DayState.from_json(self._days[(guild_id, k)]) for k in keys]

    async def clear_days(self, guild_id):
        for key in [k for k in self._days if k[0] == guild_id]:
            del self._days[key]

    async def delete_guild(self, guild_id):
        self._settings.pop(guild_id, None)
        await self.clear_days(guild_id)

    async def close(self):
        pass


class SqliteStore:
    """Local file. Queries are tiny, so they run inline rather than in a thread."""

    def __init__(self, path: str) -> None:
        self._db = sqlite3.connect(path)
        self._db.executescript(
            """
            CREATE TABLE IF NOT EXISTS guild_settings (guild_id INTEGER PRIMARY KEY, data TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS posted_days (
                guild_id INTEGER NOT NULL, day_key TEXT NOT NULL, data TEXT NOT NULL,
                PRIMARY KEY (guild_id, day_key)
            );
            """
        )
        self._db.commit()

    def _write(self, sql: str, args: tuple) -> None:
        self._db.execute(sql, args)
        self._db.commit()

    async def get_settings(self, guild_id):
        row = self._db.execute("SELECT data FROM guild_settings WHERE guild_id = ?", (guild_id,)).fetchone()
        return GuildSettings.from_json(row[0]) if row else None

    async def put_settings(self, settings):
        self._write(
            "INSERT INTO guild_settings (guild_id, data) VALUES (?, ?) "
            "ON CONFLICT(guild_id) DO UPDATE SET data = excluded.data",
            (settings.guild_id, settings.to_json()),
        )

    async def all_settings(self):
        rows = self._db.execute("SELECT data FROM guild_settings ORDER BY guild_id").fetchall()
        return [GuildSettings.from_json(r[0]) for r in rows]

    async def get_day(self, guild_id, day_key):
        row = self._db.execute(
            "SELECT data FROM posted_days WHERE guild_id = ? AND day_key = ?", (guild_id, day_key)
        ).fetchone()
        return DayState.from_json(row[0]) if row else None

    async def put_day(self, guild_id, state):
        self._write(
            "INSERT INTO posted_days (guild_id, day_key, data) VALUES (?, ?, ?) "
            "ON CONFLICT(guild_id, day_key) DO UPDATE SET data = excluded.data",
            (guild_id, state.day_key, state.to_json()),
        )

    async def days_from(self, guild_id, day_key):
        rows = self._db.execute(
            "SELECT data FROM posted_days WHERE guild_id = ? AND day_key >= ? ORDER BY day_key",
            (guild_id, day_key),
        ).fetchall()
        return [DayState.from_json(r[0]) for r in rows]

    async def clear_days(self, guild_id):
        self._write("DELETE FROM posted_days WHERE guild_id = ?", (guild_id,))

    async def delete_guild(self, guild_id):
        self._write("DELETE FROM guild_settings WHERE guild_id = ?", (guild_id,))
        await self.clear_days(guild_id)

    async def close(self):
        self._db.close()

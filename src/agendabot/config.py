"""Settings, read from environment variables. For local runs: `uv run --env-file .env agendabot`."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass


class ConfigError(Exception):
    pass


_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off", ""}


@dataclass(frozen=True)
class Config:
    """Deployment settings. Per-server choices (forum channel, role, tag, quorum notices) are made
    with /agenda setup and kept in the state store."""

    discord_token: str | None = None
    poll_minutes: int = 120
    state_backend: str = "sqlite"  # "sqlite" or "table" (Azure Table Storage)
    sqlite_path: str = "agendabot.db"
    azure_tables_endpoint: str | None = None  # https://<account>.table.core.windows.net
    azure_client_id: str | None = None  # user-assigned managed identity to sign in with
    azure_table_name: str = "postedmeetingdays"
    dry_run: bool = False
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Config:
        env = os.environ if env is None else env
        poll = _int(env, "POLL_MINUTES") or 120
        if poll < 15:
            raise ConfigError("POLL_MINUTES must be at least 15 (be gentle with dart.org)")
        backend = env.get("STATE_BACKEND", "sqlite").strip().lower()
        if backend not in ("sqlite", "table"):
            raise ConfigError("STATE_BACKEND must be 'sqlite' or 'table'")
        return cls(
            discord_token=env.get("DISCORD_TOKEN") or None,
            poll_minutes=poll,
            state_backend=backend,
            sqlite_path=env.get("SQLITE_PATH", "agendabot.db"),
            azure_tables_endpoint=env.get("AZURE_TABLES_ENDPOINT") or None,
            azure_client_id=env.get("AZURE_CLIENT_ID") or None,
            azure_table_name=env.get("AZURE_TABLE_NAME", "postedmeetingdays"),
            dry_run=_bool(env, "DRY_RUN"),
            log_level=env.get("LOG_LEVEL", "INFO").upper(),
        )

    def require_discord(self) -> None:
        if not self.discord_token:
            raise ConfigError("missing required setting: DISCORD_TOKEN")


def _int(env: Mapping[str, str], name: str) -> int | None:
    raw = (env.get(name) or "").strip()
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from None


def _bool(env: Mapping[str, str], name: str) -> bool:
    raw = (env.get(name) or "").strip().lower()
    if raw in _TRUE:
        return True
    if raw in _FALSE:
        return False
    raise ConfigError(f"{name} must be true or false, got {raw!r}")

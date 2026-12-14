import pytest

from agendabot.config import Config, ConfigError
from agendabot.store import DayState, GuildSettings, MemoryStore, SqliteStore


def test_config_defaults():
    c = Config.from_env({})
    assert c.poll_minutes == 120
    assert c.state_backend == "sqlite"


def test_config_values():
    c = Config.from_env({"DISCORD_TOKEN": "t", "POLL_MINUTES": "60", "STATE_BACKEND": "table"})
    assert (c.discord_token, c.poll_minutes, c.state_backend) == ("t", 60, "table")
    c.require_discord()


@pytest.mark.parametrize("env", [{"POLL_MINUTES": "5"}, {"POLL_MINUTES": "abc"}, {"DRY_RUN": "maybe"}, {"STATE_BACKEND": "redis"}])
def test_config_rejects_bad_values(env):
    with pytest.raises(ConfigError):
        Config.from_env(env)


def test_require_discord_needs_token():
    with pytest.raises(ConfigError, match="DISCORD_TOKEN"):
        Config.from_env({}).require_discord()


STORES = [lambda p: MemoryStore(), lambda p: SqliteStore(str(p / "state.db"))]


@pytest.mark.parametrize("make", STORES)
async def test_days_roundtrip_per_server(tmp_path, make):
    store = make(tmp_path)
    assert await store.get_day(1, "2026-12-08") is None
    s = DayState("2026-12-08", 1, "T", [1, 2], ["a", "b"], ["k"], "fp")
    await store.put_day(1, s)
    s.message_ids.append(3)  # stored copy is independent
    assert await store.get_day(1, "2026-12-08") == DayState("2026-12-08", 1, "T", [1, 2], ["a", "b"], ["k"], "fp")
    assert await store.get_day(2, "2026-12-08") is None  # other server

    await store.put_day(1, DayState("2026-12-18", 9, "U"))
    await store.put_day(1, DayState("2026-11-10", 7, "Old"))
    await store.put_day(2, DayState("2026-12-10", 5, "Other server"))
    assert [d.day_key for d in await store.days_from(1, "2026-12-08")] == ["2026-12-08", "2026-12-18"]

    await store.clear_days(1)
    assert await store.days_from(1, "2000-01-01") == []
    assert [d.day_key for d in await store.days_from(2, "2000-01-01")] == ["2026-12-10"]
    await store.close()


@pytest.mark.parametrize("make", STORES)
async def test_settings_and_delete_guild(tmp_path, make):
    store = make(tmp_path)
    assert await store.get_settings(1) is None
    a = GuildSettings(1, 100, 42, True, "Transit")
    await store.put_settings(a)
    await store.put_settings(GuildSettings(2, 200))
    assert await store.get_settings(1) == a
    assert [g.guild_id for g in await store.all_settings()] == [1, 2]

    await store.put_day(1, DayState("2026-12-08", 1, "T"))
    await store.delete_guild(1)
    assert await store.get_settings(1) is None
    assert await store.get_day(1, "2026-12-08") is None
    assert [g.guild_id for g in await store.all_settings()] == [2]
    await store.close()


async def test_sqlite_persists(tmp_path):
    path = str(tmp_path / "state.db")
    a = SqliteStore(path)
    await a.put_settings(GuildSettings(1, 100))
    await a.put_day(1, DayState("2026-12-08", 1, "T"))
    await a.close()
    b = SqliteStore(path)
    assert (await b.get_day(1, "2026-12-08")).thread_id == 1
    assert (await b.get_settings(1)).forum_channel_id == 100
    await b.close()

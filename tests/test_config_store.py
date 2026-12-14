import pytest

from agendabot.config import Config, ConfigError
from agendabot.store import DayState, MemoryStore, SqliteStore


def test_config_defaults():
    c = Config.from_env({})
    assert c.forum_tag_name == "DART"
    assert c.mention_role_id is None
    assert c.include_quorum_notices is False
    assert c.poll_minutes == 120
    assert c.state_backend == "sqlite"


def test_config_values():
    c = Config.from_env(
        {
            "DISCORD_TOKEN": "t",
            "FORUM_CHANNEL_ID": " 123 ",
            "MENTION_ROLE_ID": "456",
            "INCLUDE_QUORUM_NOTICES": "true",
            "POLL_MINUTES": "60",
            "FORUM_TAG_NAME": "Transit",
        }
    )
    assert (c.forum_channel_id, c.mention_role_id, c.include_quorum_notices, c.poll_minutes, c.forum_tag_name) == (
        123,
        456,
        True,
        60,
        "Transit",
    )
    c.require_discord()


@pytest.mark.parametrize(
    "env",
    [{"FORUM_CHANNEL_ID": "abc"}, {"POLL_MINUTES": "5"}, {"INCLUDE_QUORUM_NOTICES": "maybe"}, {"STATE_BACKEND": "redis"}],
)
def test_config_rejects_bad_values(env):
    with pytest.raises(ConfigError):
        Config.from_env(env)


def test_require_discord_names_missing_settings():
    with pytest.raises(ConfigError, match="DISCORD_TOKEN, FORUM_CHANNEL_ID"):
        Config.from_env({}).require_discord()


@pytest.mark.parametrize("make", [lambda p: MemoryStore(), lambda p: SqliteStore(str(p / "state.db"))])
async def test_store_roundtrip(tmp_path, make):
    store = make(tmp_path)
    assert await store.get("2026-12-08") is None
    s = DayState("2026-12-08", 1, "T", [1, 2], ["a", "b"], ["k"], "fp")
    await store.put(s)
    s.message_ids.append(3)  # stored copy is independent
    assert await store.get("2026-12-08") == DayState("2026-12-08", 1, "T", [1, 2], ["a", "b"], ["k"], "fp")
    await store.put(DayState("2026-12-18", 9, "U"))
    await store.put(DayState("2026-11-10", 7, "Old"))
    assert [d.day_key for d in await store.days_from("2026-12-08")] == ["2026-12-08", "2026-12-18"]
    await store.delete("2026-12-08")
    assert await store.get("2026-12-08") is None
    await store.close()


async def test_sqlite_persists(tmp_path):
    path = str(tmp_path / "state.db")
    a = SqliteStore(path)
    await a.put(DayState("2026-12-08", 1, "T"))
    await a.close()
    assert (await SqliteStore(path).get("2026-12-08")).thread_id == 1

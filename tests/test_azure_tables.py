"""TableStore's mapping onto the azure-data-tables client, with an in-memory stand-in for the client."""

import pytest
from azure.core.exceptions import ResourceNotFoundError
from azure.data.tables import UpdateMode

from agendabot.azure_tables import TableStore
from agendabot.config import Config, ConfigError
from agendabot.store import DayState, GuildSettings


class FakeTableClient:
    """Implements the TableClient methods TableStore uses: not-found errors and the OData
    filters TableStore sends (eq / ge / lt on PartitionKey and RowKey, joined by "and")."""

    def __init__(self):
        self.rows: dict[tuple[str, str], dict] = {}
        self.closed = False

    async def get_entity(self, partition_key, row_key):
        try:
            return dict(self.rows[(partition_key, row_key)])
        except KeyError:
            raise ResourceNotFoundError("Not Found") from None

    async def upsert_entity(self, entity, mode):
        assert mode == UpdateMode.REPLACE
        assert all(isinstance(entity[k], str) for k in ("PartitionKey", "RowKey", "data"))
        self.rows[(entity["PartitionKey"], entity["RowKey"])] = dict(entity)

    async def delete_entity(self, partition_key, row_key):
        if self.rows.pop((partition_key, row_key), None) is None:
            raise ResourceNotFoundError("Not Found")

    def query_entities(self, query_filter, parameters):
        ops = {"eq": lambda a, b: a == b, "ge": lambda a, b: a >= b, "lt": lambda a, b: a < b}
        clauses = []
        for clause in query_filter.split(" and "):
            field, op, param = clause.split()
            clauses.append((field, ops[op], parameters[param.lstrip("@")]))

        async def gen():
            for entity in reversed(list(self.rows.values())):  # service order isn't relied on
                if all(fn(entity[f], v) for f, fn, v in clauses):
                    yield dict(entity)

        return gen()

    async def close(self):
        self.closed = True


class FakeCredential:
    closed = False

    async def close(self):
        self.closed = True


async def test_days_and_settings():
    client, cred = FakeTableClient(), FakeCredential()
    store = TableStore(client, cred)

    assert await store.get_day(1, "2026-12-08") is None
    state = DayState("2026-12-08", 11, "DART Meetings – Tue, Dec 8, 2026", [11, 12], ["a", "b"], ["k1"], "fp")
    await store.put_day(1, state)
    assert await store.get_day(1, "2026-12-08") == state
    assert ("1", "day:2026-12-08") in client.rows

    for key in ("2026-11-10", "2027-01-26", "2026-12-18"):
        await store.put_day(1, DayState(key, 1, key))
    await store.put_day(2, DayState("2026-12-20", 1, "other server"))
    await store.put_settings(GuildSettings(1, 100, 42, True, "Transit"))
    await store.put_settings(GuildSettings(2, 200))

    # The settings row shares the partition but isn't a day.
    assert [d.day_key for d in await store.days_from(1, "2026-12-08")] == ["2026-12-08", "2026-12-18", "2027-01-26"]
    assert await store.get_settings(1) == GuildSettings(1, 100, 42, True, "Transit")
    assert [g.guild_id for g in await store.all_settings()] == [1, 2]

    await store.clear_days(1)
    assert await store.days_from(1, "2000-01-01") == []
    assert await store.get_settings(1) is not None  # settings survive a channel move

    await store.delete_guild(2)
    assert await store.get_settings(2) is None and await store.days_from(2, "2000-01-01") == []
    assert [g.guild_id for g in await store.all_settings()] == [1]

    await store.close()
    assert client.closed and cred.closed


def test_table_backend_needs_endpoint():
    with pytest.raises(ConfigError, match="AZURE_TABLES_ENDPOINT"):
        TableStore.from_config(Config(state_backend="table"))


async def test_from_config_builds_sdk_client():
    store = TableStore.from_config(
        Config(
            state_backend="table",
            azure_tables_endpoint="https://acct.table.core.windows.net/",
            azure_client_id="00000000-0000-0000-0000-000000000001",
        )
    )
    assert store._client.table_name == "postedmeetingdays"
    assert store._client.account_name == "acct"
    await store.close()

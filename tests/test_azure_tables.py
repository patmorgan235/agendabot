"""TableStore's mapping onto the azure-data-tables client, with an in-memory stand-in for the client."""

import re

import pytest
from azure.core.exceptions import ResourceNotFoundError
from azure.data.tables import UpdateMode

from agendabot.azure_tables import TableStore
from agendabot.config import Config, ConfigError
from agendabot.store import DayState


class FakeTableClient:
    """Implements the TableClient methods TableStore uses, with the SDK's not-found behavior."""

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
        self.rows[(entity["PartitionKey"], entity["RowKey"])] = dict(entity)

    async def delete_entity(self, partition_key, row_key):
        if self.rows.pop((partition_key, row_key), None) is None:
            raise ResourceNotFoundError("Not Found")

    def query_entities(self, query_filter, parameters):
        assert re.fullmatch(r"PartitionKey eq @pk and RowKey ge @rk", query_filter)

        async def gen():
            for (pk, rk), entity in reversed(list(self.rows.items())):  # service order isn't relied on
                if pk == parameters["pk"] and rk >= parameters["rk"]:
                    yield dict(entity)

        return gen()

    async def close(self):
        self.closed = True


class FakeCredential:
    closed = False

    async def close(self):
        self.closed = True


async def test_crud_and_query():
    client, cred = FakeTableClient(), FakeCredential()
    store = TableStore(client, cred)

    assert await store.get("2026-12-08") is None
    state = DayState("2026-12-08", 11, "DART Meetings – Tue, Dec 8, 2026", [11, 12], ["a", "b"], ["k1"], "fp")
    await store.put(state)
    assert await store.get("2026-12-08") == state
    assert client.rows[("day", "2026-12-08")]["PartitionKey"] == "day"

    state.fingerprint = "fp2"
    await store.put(state)
    assert (await store.get("2026-12-08")).fingerprint == "fp2"

    for key in ("2026-11-10", "2027-01-26", "2026-12-18", "2027-01-12"):
        await store.put(DayState(key, 1, key))
    days = await store.days_from("2026-12-08")
    assert [d.day_key for d in days] == ["2026-12-08", "2026-12-18", "2027-01-12", "2027-01-26"]

    await store.delete("2026-12-08")
    await store.delete("2026-12-08")  # already gone: not an error
    assert await store.get("2026-12-08") is None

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

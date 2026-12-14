"""Azure Table Storage state backend (azure-data-tables, async).

Layout: one partition per Discord server (PartitionKey = guild id). In it, RowKey "settings"
holds the server's /agenda setup choices and RowKey "day:2026-12-08" one posted meeting day.

Sign-in is Microsoft Entra ID via DefaultAzureCredential, with no storage account keys:
- In Azure Container Apps: the app's user-assigned managed identity (AZURE_CLIENT_ID picks it).
- Locally: the signed-in Azure CLI (`az login`).
The identity needs the "Storage Table Data Contributor" role on the storage account.
"""

from __future__ import annotations

from typing import Any

from azure.core.exceptions import ResourceNotFoundError
from azure.data.tables import UpdateMode
from azure.data.tables.aio import TableClient
from azure.identity.aio import DefaultAzureCredential

from agendabot.config import Config, ConfigError
from agendabot.store import DayState, GuildSettings

SETTINGS = "settings"
DAY = "day:"
DAY_END = "day;"  # ";" sorts right after ":", so RowKey < "day;" means "starts with day:"


class TableStore:
    def __init__(self, client: TableClient, credential: Any = None) -> None:
        self._client = client
        self._credential = credential

    @classmethod
    def from_config(cls, config: Config) -> TableStore:
        if not config.azure_tables_endpoint:
            raise ConfigError("STATE_BACKEND=table needs AZURE_TABLES_ENDPOINT (https://<account>.table.core.windows.net)")
        credential = DefaultAzureCredential(managed_identity_client_id=config.azure_client_id)
        client = TableClient(
            endpoint=config.azure_tables_endpoint,
            table_name=config.azure_table_name,
            credential=credential,
        )
        return cls(client, credential)

    async def _get(self, pk: str, rk: str) -> str | None:
        try:
            entity = await self._client.get_entity(pk, rk)
        except ResourceNotFoundError:
            return None
        return entity["data"]

    async def _put(self, pk: str, rk: str, data: str) -> None:
        await self._client.upsert_entity({"PartitionKey": pk, "RowKey": rk, "data": data}, mode=UpdateMode.REPLACE)

    async def _delete(self, pk: str, rk: str) -> None:
        try:
            await self._client.delete_entity(pk, rk)
        except ResourceNotFoundError:
            pass

    async def _query(self, query: str, **parameters: str) -> list[dict]:
        return [dict(e) async for e in self._client.query_entities(query, parameters=parameters)]

    # settings

    async def get_settings(self, guild_id):
        raw = await self._get(str(guild_id), SETTINGS)
        return GuildSettings.from_json(raw) if raw else None

    async def put_settings(self, settings):
        await self._put(str(settings.guild_id), SETTINGS, settings.to_json())

    async def all_settings(self):
        rows = await self._query("RowKey eq @rk", rk=SETTINGS)
        return sorted((GuildSettings.from_json(r["data"]) for r in rows), key=lambda s: s.guild_id)

    # posted days

    async def get_day(self, guild_id, day_key):
        raw = await self._get(str(guild_id), DAY + day_key)
        return DayState.from_json(raw) if raw else None

    async def put_day(self, guild_id, state):
        await self._put(str(guild_id), DAY + state.day_key, state.to_json())

    async def days_from(self, guild_id, day_key):
        rows = await self._query(
            "PartitionKey eq @pk and RowKey ge @start and RowKey lt @end",
            pk=str(guild_id), start=DAY + day_key, end=DAY_END,
        )
        return sorted((DayState.from_json(r["data"]) for r in rows), key=lambda s: s.day_key)

    async def clear_days(self, guild_id):
        rows = await self._query(
            "PartitionKey eq @pk and RowKey ge @start and RowKey lt @end", pk=str(guild_id), start=DAY, end=DAY_END
        )
        for r in rows:
            await self._delete(str(guild_id), r["RowKey"])

    async def delete_guild(self, guild_id):
        for r in await self._query("PartitionKey eq @pk", pk=str(guild_id)):
            await self._delete(str(guild_id), r["RowKey"])

    async def close(self):
        await self._client.close()
        if self._credential is not None:
            await self._credential.close()

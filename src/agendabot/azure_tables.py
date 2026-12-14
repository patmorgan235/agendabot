"""Azure Table Storage state backend (azure-data-tables, async).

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
from agendabot.store import DayState

PARTITION = "day"


class TableStore:
    """One entity per meeting day: PartitionKey "day", RowKey the date, `data` the DayState JSON."""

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

    async def get(self, day_key: str) -> DayState | None:
        try:
            entity = await self._client.get_entity(PARTITION, day_key)
        except ResourceNotFoundError:
            return None
        return DayState.from_json(entity["data"])

    async def put(self, state: DayState) -> None:
        entity = {"PartitionKey": PARTITION, "RowKey": state.day_key, "data": state.to_json()}
        await self._client.upsert_entity(entity, mode=UpdateMode.REPLACE)

    async def delete(self, day_key: str) -> None:
        try:
            await self._client.delete_entity(PARTITION, day_key)
        except ResourceNotFoundError:
            pass

    async def days_from(self, day_key: str) -> list[DayState]:
        entities = self._client.query_entities(
            "PartitionKey eq @pk and RowKey ge @rk", parameters={"pk": PARTITION, "rk": day_key}
        )
        states = [DayState.from_json(e["data"]) async for e in entities]
        return sorted(states, key=lambda s: s.day_key)

    async def close(self) -> None:
        await self._client.close()
        if self._credential is not None:
            await self._credential.close()

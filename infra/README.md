# Deploying agendabot to Azure

`main.bicep` creates everything in one resource group:

| Resource | Purpose |
|---|---|
| Container Apps environment + app `agendabot` | Runs the bot: 1 always-on replica, 0.25 vCPU / 0.5 GiB, no inbound traffic |
| Storage account (Table Storage) | Remembers which meeting days are posted. Entra ID sign-in only; account keys are disabled |
| Key Vault | Holds the Discord token. RBAC mode; deleted vaults are kept 7 days |
| User-assigned managed identity | The bot signs in as this identity: *Storage Table Data Contributor* on the storage account and *Key Vault Secrets User* on the vault, nothing else |
| Log Analytics workspace | Container logs, kept 30 days |

The Discord token lives in Key Vault; the container app references it there, so the token isn't
stored on the app itself. The container image comes from GitHub Container Registry (GHCR), built by
`.github/workflows/ci.yml` on every push to `main`.

**Cost:** the always-on replica is the main cost; storage and logs are pennies. Container Apps
bills per second of vCPU and memory after a monthly free grant. Check the
[Azure pricing calculator](https://azure.microsoft.com/pricing/calculator/) for your region before deploying.

## One-time setup

1. **Check the image is public.** Azure pulls it without credentials. Packages published from this
   public repo have been public so far; if a pull fails, open GitHub → your profile → Packages →
   `agendabot` → Package settings → Change visibility → Public.

2. **Register the resource providers** (only needed once per subscription):
   ```sh
   az provider register -n Microsoft.App --wait
   az provider register -n Microsoft.OperationalInsights --wait
   ```

3. **Deploy.** Pick the image tag (the git commit SHA CI built) and enter the token without echoing it:
   ```sh
   az group create -n agendabot-rg -l southcentralus

   export AGENDABOT_IMAGE=ghcr.io/patmorgan235/agendabot:$(git rev-parse HEAD)
   export FORUM_CHANNEL_ID=<forum channel id>
   export MENTION_ROLE_ID=<role id, or leave unset for no ping>
   read -rs DISCORD_TOKEN && export DISCORD_TOKEN

   az deployment group create -g agendabot-rg --parameters infra/main.bicepparam
   ```
   The first deploy needs `DISCORD_TOKEN`: it's written into Key Vault. On later deploys, leave
   `DISCORD_TOKEN` unset to keep the stored token. Re-running the command is safe: it updates
   whatever changed.

4. **Watch it start:**
   ```sh
   az containerapp logs show -n agendabot -g agendabot-rg --follow
   ```
   The new role assignment can take a few minutes to apply. If the first check logs a 403 from
   Table Storage, the bot retries after 10 minutes on its own.

> Azure starts with an empty state table, so it doesn't know about posts made by a local test run.
> Point the local test at a different forum channel, or delete the test posts before going live.

## Updating

Deploy a new image after CI builds it:
```sh
az containerapp update -n agendabot -g agendabot-rg --image ghcr.io/patmorgan235/agendabot:<sha>
```
Change settings (channel, role, poll interval) by re-running the deploy command in step 3.

### Changing the Discord token

If you reset the token in the Discord Developer Portal, either:

- **Re-run the deploy** from step 3 with the new `DISCORD_TOKEN` exported. No extra permissions needed.
- **Or set it in Key Vault directly.** This needs the *Key Vault Secrets Officer* role on the vault
  for your own account, once:
  ```sh
  KV=$(az deployment group show -g agendabot-rg -n main --query properties.outputs.keyVaultName.value -o tsv)
  az role assignment create --role "Key Vault Secrets Officer" \
    --assignee "$(az ad signed-in-user show --query id -o tsv)" \
    --scope "$(az keyvault show -n "$KV" --query id -o tsv)"
  read -rs T && az keyvault secret set --vault-name "$KV" -n discord-token --value "$T" -o none; unset T
  ```

Either way, the app picks up the new value within about 30 minutes. To switch right away:
```sh
az containerapp revision restart -n agendabot -g agendabot-rg \
  --revision "$(az containerapp show -n agendabot -g agendabot-rg --query properties.latestRevisionName -o tsv)"
```

## Removing it

```sh
az group delete -n agendabot-rg
```
This deletes the bot and its state table. Forum posts already in Discord stay.

Key Vault keeps a deleted vault for 7 days and reserves its name. To redeploy into a resource group
with the same name within that time, purge it first:
```sh
az keyvault list-deleted --query "[?starts_with(name, 'agendabot-')].name" -o tsv   # find it
az keyvault purge -n <vault name>
```

## Running against Azure state from your machine

With `az login` done and *Storage Table Data Contributor* granted to your own account on the
storage account, a local run can use the same table:
```sh
STATE_BACKEND=table AZURE_TABLES_ENDPOINT=https://<account>.table.core.windows.net/ uv run --env-file .env agendabot
```

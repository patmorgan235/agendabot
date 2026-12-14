# Deploying agendabot to Azure

`main.bicep` creates everything in one resource group:

| Resource | Purpose |
|---|---|
| Container Apps environment + app `agendabot` | Runs the bot: 1 always-on replica, 0.25 vCPU / 0.5 GiB, no inbound traffic |
| Storage account (Table Storage) | Remembers which meeting days are posted. Entra ID sign-in only; account keys are disabled |
| User-assigned managed identity | The bot signs in to Table Storage as this identity (*Storage Table Data Contributor* on the account only) |
| Log Analytics workspace | Container logs, kept 30 days |

The Discord token is stored as a Container Apps secret. The container image comes from GitHub Container
Registry (GHCR), built by `.github/workflows/ci.yml` on every push to `main`.

**Cost:** the always-on replica is the main cost; storage and logs are pennies. Container Apps
bills per second of vCPU and memory after a monthly free grant. Check the
[Azure pricing calculator](https://azure.microsoft.com/pricing/calculator/) for your region before deploying.

## One-time setup

1. **Make the image public.** After CI's first push to `main`, open
   GitHub → your profile → Packages → `agendabot` → Package settings → Change visibility → Public.
   (The repo is public already. A private image would need registry credentials in the app.)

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
   Re-running the same command is safe: it updates whatever changed.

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
Change settings (channel, role, poll interval, token) by re-running the deploy command in step 3.

## Removing it

```sh
az group delete -n agendabot-rg
```
This deletes the bot and its state table. Forum posts already in Discord stay.

## Running against Azure state from your machine

With `az login` done and *Storage Table Data Contributor* granted to your own account on the
storage account, a local run can use the same table:
```sh
STATE_BACKEND=table AZURE_TABLES_ENDPOINT=https://<account>.table.core.windows.net/ uv run --env-file .env agendabot
```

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

## Deploying with GitHub Actions (recommended)

The `deploy` job in `.github/workflows/ci.yml` runs after every push to `main` (and from the
**Run workflow** button): tests → image → deploy. It signs in to Azure with GitHub's OIDC token, so
no Azure credentials are stored in GitHub. Until the setup below is done, the job is skipped.

### One-time setup

1. **Run the setup script** (needs `az` signed in as a subscription Owner, and `gh` signed in):
   ```sh
   infra/setup-github-deploy.sh agendabot-rg southcentralus
   ```
   It creates the resource group and a managed identity `agendabot-github-deploy` that trusts only
   this repo's `production` environment. That identity gets *Contributor* on the resource group, plus
   *Role Based Access Control Administrator* with a condition that lets it grant only the two roles
   `main.bicep` needs. It also creates the `production` environment and sets the `AZURE_*` repository
   variables. Safe to re-run.

2. **Add the bot token to GitHub:**
   ```sh
   gh secret set DISCORD_TOKEN --env production      # prompts; input is hidden
   ```
   Optional repository variable: `POLL_MINUTES`. Until the token is set, the deploy job stops early
   with a warning.

3. **Deploy:** push to `main`, or Actions → CI → **Run workflow**. The job waits for the new revision
   to be running and fails with the container's recent logs if it isn't.

4. **Set up each server:** an admin runs `/agenda setup channel:#forum` in Discord. The forum
   channel, ping role, tag and quorum notices are per server and stored in Table Storage, not in
   the deployment.

Optional: in GitHub → Settings → Environments → `production`, add yourself as a required reviewer
to approve each deploy before it runs.

To change `POLL_MINUTES` or the token, update the variable or secret, then run the workflow again.
The deploy writes the token into Key Vault each time.

The image must be public, since Azure pulls it without credentials. Packages published from this
public repo have been public so far; if a pull fails, open GitHub → your profile → Packages →
`agendabot` → Package settings → Change visibility → Public.

> Azure starts with an empty state table, so it doesn't know about posts or setup from a local
> test run. Run `/agenda setup` again once the Azure bot is up, and delete any test posts.

## Deploying by hand

1. **Register the resource providers** (only needed once per subscription):
   ```sh
   az provider register -n Microsoft.App --wait
   az provider register -n Microsoft.OperationalInsights --wait
   ```

2. **Deploy.** Pick the image tag (the git commit SHA CI built) and enter the token without echoing it:
   ```sh
   az group create -n agendabot-rg -l southcentralus

   export AGENDABOT_IMAGE=ghcr.io/patmorgan235/agendabot:$(git rev-parse HEAD)
   read -rs DISCORD_TOKEN && export DISCORD_TOKEN

   az deployment group create -g agendabot-rg --parameters infra/main.bicepparam
   ```
   The first deploy needs `DISCORD_TOKEN`: it's written into Key Vault. On later deploys, leave
   `DISCORD_TOKEN` unset to keep the stored token. Re-running the command is safe: it updates
   whatever changed.

3. **Watch it start:**
   ```sh
   az containerapp logs show -n agendabot -g agendabot-rg --follow
   ```
   The new role assignment can take a few minutes to apply. If the first check logs a 403 from
   Table Storage, the bot retries after 10 minutes on its own.

## Updating by hand

With GitHub Actions set up, pushing to `main` deploys. By hand, deploy a new image after CI builds it:
```sh
az containerapp update -n agendabot -g agendabot-rg --image ghcr.io/patmorgan235/agendabot:<sha>
```
Change settings (channel, role, poll interval) by re-running the deploy command above.

### Changing the Discord token

If you reset the token in the Discord Developer Portal, either:

- **Update the `DISCORD_TOKEN` secret in GitHub and run the workflow**, or re-run the manual deploy
  with the new `DISCORD_TOKEN` exported. No extra permissions needed.
- **Or set it in Key Vault directly.** This needs the *Key Vault Secrets Officer* role on the vault
  for your own account, once:
  ```sh
  KV=$(az keyvault list -g agendabot-rg --query "[0].name" -o tsv)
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
This deletes the bot, its state table and the GitHub deploy identity (re-run
`infra/setup-github-deploy.sh` to deploy again). Forum posts already in Discord stay.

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

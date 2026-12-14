#!/usr/bin/env bash
# One-time setup so GitHub Actions can deploy agendabot to Azure.
#
# Creates (or reuses):
#   - the resource group
#   - a managed identity "agendabot-github-deploy" that trusts only this repo's
#     "production" environment (GitHub OIDC; no secrets stored in GitHub for Azure)
#   - its roles on the resource group: Contributor, plus Role Based Access Control Administrator
#     limited by a condition to granting the two roles main.bicep needs
#   - the "production" GitHub environment and the AZURE_* repository variables
#
# Needs: az (signed in as an Owner of the subscription) and gh (signed in with repo admin).
# Usage: infra/setup-github-deploy.sh [resource-group] [region]
set -euo pipefail

RG="${1:-agendabot-rg}"
LOCATION="${2:-southcentralus}"
REPO="$(gh repo view --json nameWithOwner -q .nameWithOwner)"
ENVIRONMENT="production"
IDENTITY="agendabot-github-deploy"

# Roles main.bicep assigns to the bot's own identity.
STORAGE_TABLE_DATA_CONTRIBUTOR="0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3"
KEY_VAULT_SECRETS_USER="4633458b-17de-408a-b874-0445c86b69e6"

SUBSCRIPTION_ID="$(az account show --query id -o tsv)"
TENANT_ID="$(az account show --query tenantId -o tsv)"
echo "Subscription: $(az account show --query name -o tsv) ($SUBSCRIPTION_ID)"
echo "Repo:         $REPO, environment '$ENVIRONMENT'"
echo "Target:       resource group '$RG' in $LOCATION"

az group create -n "$RG" -l "$LOCATION" -o none
RG_ID="$(az group show -n "$RG" --query id -o tsv)"

az identity create -g "$RG" -n "$IDENTITY" -o none
CLIENT_ID="$(az identity show -g "$RG" -n "$IDENTITY" --query clientId -o tsv)"
PRINCIPAL_ID="$(az identity show -g "$RG" -n "$IDENTITY" --query principalId -o tsv)"

# The subject GitHub puts in the job's sign-in token. Ask GitHub for its prefix: depending on the
# repo's settings it's "repo:owner/name" or the immutable "repo:owner@<id>/name@<id>".
PREFIX="$(gh api "repos/${REPO}/actions/oidc/customization/sub" --jq '.sub_claim_prefix // empty' 2>/dev/null || true)"
SUBJECT="${PREFIX:-repo:${REPO}}:environment:${ENVIRONMENT}"
CURRENT="$(az identity federated-credential show -g "$RG" --identity-name "$IDENTITY" -n github-production \
  --query subject -o tsv 2>/dev/null || true)"
if [ "$CURRENT" != "$SUBJECT" ]; then
  verb=create; [ -n "$CURRENT" ] && verb=update
  az identity federated-credential "$verb" -g "$RG" --identity-name "$IDENTITY" -n github-production \
    --issuer https://token.actions.githubusercontent.com \
    --subject "$SUBJECT" \
    --audiences api://AzureADTokenExchange -o none
fi
echo "Trusted subject: $SUBJECT"

assign() { # role, [condition]
  # Filter by principal ID locally: --assignee would look the identity up in Entra ID, which
  # fails for a few minutes after the identity is created.
  if [ -z "$(az role assignment list --scope "$RG_ID" \
      --query "[?principalId=='$PRINCIPAL_ID' && roleDefinitionName=='$1'].id | [0]" -o tsv)" ]; then
    local extra=()
    [ -n "${2:-}" ] && extra=(--condition "$2" --condition-version 2.0)
    # A new identity can take a moment to be visible to role assignments; retry briefly.
    for _ in 1 2 3 4 5 6; do
      if az role assignment create --assignee-object-id "$PRINCIPAL_ID" --assignee-principal-type ServicePrincipal \
        --role "$1" --scope "$RG_ID" "${extra[@]}" -o none 2>/dev/null; then
        return 0
      fi
      sleep 10
    done
    az role assignment create --assignee-object-id "$PRINCIPAL_ID" --assignee-principal-type ServicePrincipal \
      --role "$1" --scope "$RG_ID" "${extra[@]}" -o none
  fi
}

assign Contributor
ALLOWED="{${STORAGE_TABLE_DATA_CONTRIBUTOR}, ${KEY_VAULT_SECRETS_USER}}"
CONDITION="((!(ActionMatches{'Microsoft.Authorization/roleAssignments/write'})) OR (@Request[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals ${ALLOWED})) AND ((!(ActionMatches{'Microsoft.Authorization/roleAssignments/delete'})) OR (@Resource[Microsoft.Authorization/roleAssignments:RoleDefinitionId] ForAnyOfAnyValues:GuidEquals ${ALLOWED}))"
assign "Role Based Access Control Administrator" "$CONDITION"

gh api -X PUT "repos/${REPO}/environments/${ENVIRONMENT}" --silent
gh variable set AZURE_CLIENT_ID --body "$CLIENT_ID"
gh variable set AZURE_TENANT_ID --body "$TENANT_ID"
gh variable set AZURE_SUBSCRIPTION_ID --body "$SUBSCRIPTION_ID"
gh variable set AZURE_RESOURCE_GROUP --body "$RG"

cat <<EOF

Azure side is ready. Still needed in GitHub (the bot token from the Discord setup in PLAN.md):

  gh secret set DISCORD_TOKEN --env ${ENVIRONMENT}      # prompts for the token; input is hidden

Then deploy: push to main, or run the CI workflow from the Actions tab.
Once the bot is running, an admin in each server picks the forum channel with /agenda setup.
EOF

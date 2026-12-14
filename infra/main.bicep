// agendabot on Azure Container Apps.
//
// Creates, in the target resource group:
//   - Log Analytics workspace (container logs, 30-day retention)
//   - Storage account with the table that records posted meeting days (Entra ID auth only, no keys)
//   - Key Vault holding the Discord token (RBAC mode)
//   - User-assigned managed identity with "Storage Table Data Contributor" on the storage account
//     and "Key Vault Secrets User" on the vault, nothing else
//   - Container Apps environment and the app: 1 always-on replica, no ingress
//
// Deploy: see infra/README.md.

@description('Azure region. Defaults to the resource group\'s.')
param location string = resourceGroup().location

@description('Base name for resources.')
param name string = 'agendabot'

@description('Container image to run, e.g. ghcr.io/patmorgan235/agendabot:<git sha>.')
param image string

@secure()
@description('Discord bot token. Required on the first deploy; afterwards, leave empty to keep the token already in Key Vault.')
param discordToken string = ''

@description('ID of the Discord forum channel to post in.')
param forumChannelId string

@description('Role to ping when a new meeting day is posted. Empty for no ping.')
param mentionRoleId string = ''

@description('Name of the forum tag applied to posts.')
param forumTagName string = 'DART'

@description('Also post "Notice of Possible Quorum" entries.')
param includeQuorumNotices bool = false

@minValue(15)
@description('Minutes between checks of dart.org.')
param pollMinutes int = 120

var suffix = uniqueString(resourceGroup().id)
var tableName = 'postedmeetingdays'
// Built-in role: Storage Table Data Contributor
var tableDataContributor = subscriptionResourceId(
  'Microsoft.Authorization/roleDefinitions',
  '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3'
)
// Built-in role: Key Vault Secrets User (read secret values)
var keyVaultSecretsUser = subscriptionResourceId(
  'Microsoft.Authorization/roleDefinitions',
  '4633458b-17de-408a-b874-0445c86b69e6'
)
var tokenSecretName = 'discord-token'

resource logs 'Microsoft.OperationalInsights/workspaces@2022-10-01' = {
  name: '${name}-logs'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource storage 'Microsoft.Storage/storageAccounts@2023-01-01' = {
  name: take('${name}${suffix}', 24)
  location: location
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    allowSharedKeyAccess: false // Entra ID only
    allowBlobPublicAccess: false
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
  }
}

resource tableService 'Microsoft.Storage/storageAccounts/tableServices@2023-01-01' = {
  parent: storage
  name: 'default'
}

resource table 'Microsoft.Storage/storageAccounts/tableServices/tables@2023-01-01' = {
  parent: tableService
  name: tableName
}

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${name}-id'
  location: location
}

resource tableAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storage.id, identity.id, tableDataContributor)
  scope: storage
  properties: {
    roleDefinitionId: tableDataContributor
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: take('${name}-${suffix}', 24)
  location: location
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
  }
}

// Written only when a token is passed, so later deploys keep the stored one.
resource tokenSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = if (!empty(discordToken)) {
  parent: vault
  name: tokenSecretName
  properties: {
    value: discordToken
  }
}

resource vaultAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, identity.id, keyVaultSecretsUser)
  scope: vault
  properties: {
    roleDefinitionId: keyVaultSecretsUser
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
  }
}

resource environment 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${name}-env'
  location: location
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
  }
}

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: name
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    managedEnvironmentId: environment.id
    configuration: {
      activeRevisionsMode: 'Single'
      // No ingress: the bot only makes outbound connections.
      // A versionless Key Vault reference: Container Apps picks up a new token value
      // within about 30 minutes of it being set in the vault, without a redeploy.
      secrets: [
        {
          name: 'discord-token'
          keyVaultUrl: '${vault.properties.vaultUri}secrets/${tokenSecretName}'
          identity: identity.id
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'bot'
          image: image
          resources: {
            cpu: json('0.25')
            memory: '0.5Gi'
          }
          env: [
            { name: 'DISCORD_TOKEN', secretRef: 'discord-token' }
            { name: 'FORUM_CHANNEL_ID', value: forumChannelId }
            { name: 'MENTION_ROLE_ID', value: mentionRoleId }
            { name: 'FORUM_TAG_NAME', value: forumTagName }
            { name: 'INCLUDE_QUORUM_NOTICES', value: string(includeQuorumNotices) }
            { name: 'POLL_MINUTES', value: string(pollMinutes) }
            { name: 'STATE_BACKEND', value: 'table' }
            { name: 'AZURE_TABLES_ENDPOINT', value: storage.properties.primaryEndpoints.table }
            { name: 'AZURE_TABLE_NAME', value: tableName }
            { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
          ]
        }
      ]
      // Exactly one replica: two would both post the same meeting day.
      scale: {
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
  dependsOn: [
    tableAccess
    table
    vaultAccess
    tokenSecret
  ]
}

output appName string = app.name
output storageAccount string = storage.name
output tableEndpoint string = storage.properties.primaryEndpoints.table
output keyVaultName string = vault.name

// Pix Django lab -- Azure production shape (Bicep).
//
//   az group create -n rg-pix-lab -l brazilsouth
//   az deployment group create -g rg-pix-lab -f infra/main.bicep \
//     -p sqlAdminPassword='<strong-password>' apiImage='<acr>/pix-api:latest'
//
// What this provisions:
//   Container Apps (api + publisher, same image, different command)
//   Azure SQL (SQL Server) -- the production database; local dev uses Postgres
//   Service Bus namespace + queue (duplicate detection on, message_id = event id)
//   Key Vault (Service Bus connection string and SQL password; apps read them via managed identity)
//   Container Registry + Log Analytics
//
// Honest limits: no VNet/private endpoints, no Front Door/WAF, SQL auth for
// the lab (production: Microsoft Entra auth + private endpoint). The apiImage
// must be built and pushed first (see infra/README.md); until then deploy with
// the default placeholder image to validate the template.

@description('Azure region')
param location string = resourceGroup().location

@description('Short prefix for resource names')
param prefix string = 'pixlab'

@description('Container image for api/publisher (build backend/Dockerfile, push to the ACR below)')
param apiImage string = 'mcr.microsoft.com/azuredocs/containerapps-helloworld:latest'

@description('Azure SQL admin login')
param sqlAdminLogin string = 'pixadmin'

@secure()
@description('Azure SQL admin password')
param sqlAdminPassword string

var suffix = uniqueString(resourceGroup().id)
var queueName = 'pix-payment-events'

// --- Identity: one user-assigned identity for both container apps ----------
resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: '${prefix}-identity'
  location: location
}

// --- Observability -----------------------------------------------------------
resource logs 'Microsoft.OperationalInsights/workspaces@2022-10-01' = {
  name: '${prefix}-logs'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

// --- Container registry ------------------------------------------------------
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: '${prefix}acr${suffix}'
  location: location
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: false }
}

resource acrPull 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(acr.id, identity.id, 'AcrPull')
  scope: acr
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    // AcrPull
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
  }
}

// --- Azure SQL (production database; SQL Server) -----------------------------
resource sqlServer 'Microsoft.Sql/servers@2023-08-01-preview' = {
  name: '${prefix}-sql-${suffix}'
  location: location
  properties: {
    administratorLogin: sqlAdminLogin
    administratorLoginPassword: sqlAdminPassword
    minimalTlsVersion: '1.2'
    publicNetworkAccess: 'Enabled' // lab only; production: private endpoint
  }
}

resource sqlDb 'Microsoft.Sql/servers/databases@2023-08-01-preview' = {
  parent: sqlServer
  name: 'pix'
  location: location
  sku: { name: 'S0', tier: 'Standard' }
  properties: { collation: 'SQL_Latin1_General_CP1_CI_AS' }
}

// Allow Azure services (Container Apps egress) to reach the server (lab only).
resource sqlFirewallAzure 'Microsoft.Sql/servers/firewallRules@2023-08-01-preview' = {
  parent: sqlServer
  name: 'AllowAzureServices'
  properties: { startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }
}

// --- Service Bus --------------------------------------------------------------
resource serviceBus 'Microsoft.ServiceBus/namespaces@2022-10-01-preview' = {
  name: '${prefix}-sb-${suffix}'
  location: location
  sku: { name: 'Standard', tier: 'Standard' }
}

resource queue 'Microsoft.ServiceBus/namespaces/queues@2022-10-01-preview' = {
  parent: serviceBus
  name: queueName
  properties: {
    // message_id = outbox event id, so the broker itself deduplicates
    // at-least-once redeliveries inside the detection window.
    requiresDuplicateDetection: true
    duplicateDetectionHistoryTimeWindow: 'PT10M'
    lockDuration: 'PT1M'
    maxDeliveryCount: 10
    deadLetteringOnMessageExpiration: true
  }
}

resource sbSender 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(queue.id, identity.id, 'ServiceBusDataSender')
  scope: queue
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    // Azure Service Bus Data Sender
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '69a216fc-b8fb-44d8-bc22-1f3c2cd27a39')
  }
}

// --- Key Vault ----------------------------------------------------------------
resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: '${prefix}-kv-${suffix}'
  location: location
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
  }
}

resource kvSecretsUser 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyVault.id, identity.id, 'KeyVaultSecretsUser')
  scope: keyVault
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    // Key Vault Secrets User
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
  }
}

// The namespace's built-in rule; production would scope a send-only rule
// (or drop connection strings entirely for managed-identity auth).
resource sbAuthRule 'Microsoft.ServiceBus/namespaces/authorizationRules@2022-10-01-preview' existing = {
  parent: serviceBus
  name: 'RootManageSharedAccessKey'
}

resource sbConnectionSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'servicebus-connection-string'
  properties: {
    value: sbAuthRule.listKeys().primaryConnectionString
  }
}

resource sqlPasswordSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: keyVault
  name: 'sql-password'
  properties: {
    value: sqlAdminPassword
  }
}

// --- Container Apps -----------------------------------------------------------
resource containerEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: '${prefix}-env'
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

var sharedEnv = [
  { name: 'OUTBOX_TRANSPORT', value: 'azure_service_bus' }
  { name: 'AZURE_SERVICEBUS_QUEUE_NAME', value: queueName }
  { name: 'DEMO_ENDPOINTS_ENABLED', value: '0' }
  { name: 'AZURE_SERVICEBUS_CONNECTION_STRING', secretRef: 'servicebus-connection-string' }
  // backend/config/settings.py reads these four; SQL_HOST is what selects Azure SQL.
  { name: 'SQL_HOST', value: sqlServer.properties.fullyQualifiedDomainName }
  { name: 'SQL_NAME', value: sqlDb.name }
  { name: 'SQL_USER', value: sqlAdminLogin }
  { name: 'SQL_PASSWORD', secretRef: 'sql-password' }
]

var sharedSecrets = [
  {
    name: 'servicebus-connection-string'
    keyVaultUrl: sbConnectionSecret.properties.secretUri
    identity: identity.id
  }
  {
    name: 'sql-password'
    keyVaultUrl: sqlPasswordSecret.properties.secretUri
    identity: identity.id
  }
]

resource apiApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${prefix}-api'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    managedEnvironmentId: containerEnv.id
    configuration: {
      ingress: { external: true, targetPort: 8000, transport: 'auto' }
      registries: [
        { server: acr.properties.loginServer, identity: identity.id }
      ]
      secrets: sharedSecrets
    }
    template: {
      containers: [
        {
          name: 'api'
          image: apiImage
          args: ['api']
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: sharedEnv
        }
      ]
      scale: { minReplicas: 1, maxReplicas: 3 }
    }
  }
  dependsOn: [sbSender, kvSecretsUser, acrPull, sqlFirewallAzure]
}

// The outbox publisher is the same image with a different entrypoint arg:
// a background worker, no ingress, exactly one replica is enough (the
// claim/lease design tolerates more).
resource publisherApp 'Microsoft.App/containerApps@2024-03-01' = {
  name: '${prefix}-publisher'
  location: location
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    managedEnvironmentId: containerEnv.id
    configuration: {
      registries: [
        { server: acr.properties.loginServer, identity: identity.id }
      ]
      secrets: sharedSecrets
    }
    template: {
      containers: [
        {
          name: 'publisher'
          image: apiImage
          args: ['publisher']
          resources: { cpu: json('0.25'), memory: '0.5Gi' }
          env: sharedEnv
        }
      ]
      scale: { minReplicas: 1, maxReplicas: 1 }
    }
  }
  dependsOn: [sbSender, kvSecretsUser, acrPull, sqlFirewallAzure]
}

output apiUrl string = 'https://${apiApp.properties.configuration.ingress.fqdn}'
output acrLoginServer string = acr.properties.loginServer
output serviceBusNamespace string = serviceBus.name
output queueNameOut string = queueName
output sqlServerFqdn string = sqlServer.properties.fullyQualifiedDomainName
output keyVaultName string = keyVault.name

// Job discovery pipeline - Azure infrastructure (Bicep).
//
// Why Bicep: Azure-native, no state file to store/lock, first-class `az deployment` support,
// day-0 coverage of every resource used here, and it reads closely to the ARM schema.
//
// Hosting: Azure Functions *Flex Consumption* (FC1) - the current recommended serverless plan.
// Pay-per-execution, scales to zero, per-function scaling for queue/Service Bus triggers,
// managed-identity deployment storage. (Linux Consumption/Y1 is being retired.)
//
// Secrets: stored in Key Vault; the Function App reads them through Key Vault references using
// its managed identity. Storage + Service Bus use identity-based connections (no keys at all).

targetScope = 'resourceGroup'

@description('Short prefix for all resource names (3-12 lowercase letters/digits).')
@minLength(3)
@maxLength(12)
param namePrefix string = 'jobpipe'

param location string = resourceGroup().location

@description('Python version for the Function App.')
@allowed(['3.11', '3.12'])
param pythonVersion string = '3.12'

// ---- secrets (supplied at deploy time; never committed) ------------------------------------
@secure()
param braveApiKey string
@secure()
param firecrawlApiKey string
@secure()
param geminiApiKey string
@secure()
param postgresAdminPassword string
@secure()
@description('Notification provider credential (ntfy token / Pushover app token / Telegram bot token). May be empty for ntfy public topics.')
param notificationApiKey string = ''

// ---- behaviour (all overridable) -------------------------------------------------------------
param notificationProvider string = 'ntfy'
param notificationTarget string = ''
param matchNotificationThreshold int = 85
param searchSchedule string = '0 */30 * * * *'
param maintenanceSchedule string = '0 */15 * * * *'
param braveResultsPerQuery int = 20
@description('Hard cap on Firecrawl calls per UTC day (0 = none)')
param firecrawlLimitPerDay int = 100
@description('Hard cap per ISO week (0 = none)')
param firecrawlLimitPerWeek int = 0
@description('Hard cap per month (0 = none)')
param firecrawlLimitPerMonth int = 0
param searchMaxNewJobsPerRun int = 100

@description('Service Bus lock duration (ISO 8601). Must exceed the worst-case evaluation time.')
param serviceBusLockDuration string = 'PT5M'
@minValue(1)
param serviceBusMaxDeliveryCount int = 5
@minValue(1)
param storageQueueMaxDequeueCount int = 5

@allowed(['Basic', 'Standard'])
@description('Basic is pennies/month. Standard (~$10/mo) adds Service Bus duplicate detection; the app is idempotent either way.')
param serviceBusSku string = 'Basic'

@description('Concurrency/cost ceilings. Flex Consumption instance cap bounds worst-case API spend and DB connections.')
@minValue(1)
@maxValue(1000)
param maxInstanceCount int = 10
@allowed([512, 2048, 4096])
param instanceMemoryMB int = 2048

param postgresAdminLogin string = 'jobsadmin'
param postgresDatabaseName string = 'jobs'
@allowed(['Standard_B1ms', 'Standard_B2s'])
param postgresSku string = 'Standard_B1ms'
param postgresStorageGB int = 32

@description('Object ID of the person/group that should be able to edit config blobs and read Key Vault (optional).')
param adminPrincipalId string = ''

// ---- names ---------------------------------------------------------------------------------------
var suffix = uniqueString(resourceGroup().id)
var storageName = toLower('${namePrefix}st${take(suffix, 8)}')
var funcName = '${namePrefix}-func-${take(suffix, 6)}'
var planName = '${namePrefix}-plan'
var sbName = '${namePrefix}-sb-${take(suffix, 6)}'
var kvName = '${take(namePrefix, 8)}-kv-${take(suffix, 8)}'
var pgName = '${namePrefix}-pg-${take(suffix, 6)}'
var lawName = '${namePrefix}-logs'
var aiName = '${namePrefix}-ai'
var deployContainer = 'app-package'
var ingestQueue = 'job-urls'
var notifyQueue = 'job-notifications'
var sbQueue = 'scraped-jobs'

// ---- built-in role definition IDs ------------------------------------------------------------------
var roles = {
  storageBlobOwner: 'b7e6dc6d-f1e8-4753-8033-0f276bb0955b'
  storageQueueContributor: '974c5e8b-45b9-4653-ba55-5f855dd0fb88'
  storageTableContributor: '0a9a7e1f-b9d0-4cc4-a60d-0319b160aaa3'
  storageAccountContributor: '17d1049b-9a84-46fb-8f53-869881c3d3ab'
  sbDataOwner: '090c5cfd-751d-490a-894a-3ce6f1109419'
  kvSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
  kvSecretsOfficer: 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
  monitoringMetricsPublisher: '3913510d-42f4-4e42-8a64-420c390055eb'
}

// ---- observability ---------------------------------------------------------------------------------
resource law 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: lawName
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
  }
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: aiName
  location: location
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: law.id
    DisableLocalAuth: true // Entra-authenticated ingestion only
  }
}

// ---- storage (queues, config blobs, function package) ------------------------------------------------
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageName
  location: location
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
    supportsHttpsTrafficOnly: true
    allowSharedKeyAccess: false // identity-only; no account keys in circulation
    defaultToOAuthAuthentication: true
  }
}

resource blobSvc 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
}

resource packageContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobSvc
  name: deployContainer
}

resource configContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobSvc
  name: 'config' // profile.json + search_queries.json live here; editable without redeploying
}

resource queueSvc 'Microsoft.Storage/storageAccounts/queueServices@2023-05-01' = {
  parent: storage
  name: 'default'
}

resource qIngest 'Microsoft.Storage/storageAccounts/queueServices/queues@2023-05-01' = {
  parent: queueSvc
  name: ingestQueue
}
resource qIngestPoison 'Microsoft.Storage/storageAccounts/queueServices/queues@2023-05-01' = {
  parent: queueSvc
  name: '${ingestQueue}-poison'
}
resource qNotify 'Microsoft.Storage/storageAccounts/queueServices/queues@2023-05-01' = {
  parent: queueSvc
  name: notifyQueue
}
resource qNotifyPoison 'Microsoft.Storage/storageAccounts/queueServices/queues@2023-05-01' = {
  parent: queueSvc
  name: '${notifyQueue}-poison'
}

// ---- Service Bus ---------------------------------------------------------------------------------------
resource sb 'Microsoft.ServiceBus/namespaces@2024-01-01' = {
  name: sbName
  location: location
  sku: { name: serviceBusSku, tier: serviceBusSku }
  properties: {
    minimumTlsVersion: '1.2'
    disableLocalAuth: true // identity-only
  }
}

resource sbScraped 'Microsoft.ServiceBus/namespaces/queues@2024-01-01' = {
  parent: sb
  name: sbQueue
  properties: {
    lockDuration: serviceBusLockDuration
    maxDeliveryCount: serviceBusMaxDeliveryCount
    deadLetteringOnMessageExpiration: true
    defaultMessageTimeToLive: 'P7D'
    requiresDuplicateDetection: serviceBusSku == 'Standard'
    duplicateDetectionHistoryTimeWindow: 'PT1H'
    maxSizeInMegabytes: 1024
  }
}

// ---- PostgreSQL --------------------------------------------------------------------------------------
resource pg 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: pgName
  location: location
  sku: { name: postgresSku, tier: 'Burstable' }
  properties: {
    version: '16'
    administratorLogin: postgresAdminLogin
    administratorLoginPassword: postgresAdminPassword
    storage: { storageSizeGB: postgresStorageGB, autoGrow: 'Enabled' }
    backup: { backupRetentionDays: 7, geoRedundantBackup: 'Disabled' }
    highAvailability: { mode: 'Disabled' }
    network: { publicNetworkAccess: 'Enabled' } // see docs/DEPLOYMENT.md "Hardening" for private networking
  }
}

resource pgDb 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: pg
  name: postgresDatabaseName
  properties: { charset: 'UTF8', collation: 'en_US.utf8' }
}

// Allows Azure services (the Function App) to connect. Tighten to the Function App's outbound
// IPs or a VNet for production hardening.
resource pgFirewallAzure 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2024-08-01' = {
  parent: pg
  name: 'AllowAzureServices'
  properties: { startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }
}

// ---- Key Vault -----------------------------------------------------------------------------------------
resource kv 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: kvName
  location: location
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    publicNetworkAccess: 'Enabled'
  }
}

var databaseUrl = 'postgresql://${postgresAdminLogin}:${uriComponent(postgresAdminPassword)}@${pg.properties.fullyQualifiedDomainName}:5432/${postgresDatabaseName}?sslmode=require'

resource secBrave 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: kv
  name: 'brave-api-key'
  properties: { value: braveApiKey }
}
resource secFirecrawl 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: kv
  name: 'firecrawl-api-key'
  properties: { value: firecrawlApiKey }
}
resource secGemini 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: kv
  name: 'gemini-api-key'
  properties: { value: geminiApiKey }
}
resource secDb 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: kv
  name: 'database-connection-string'
  properties: { value: databaseUrl }
}
resource secNotify 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = if (!empty(notificationApiKey)) {
  parent: kv
  name: 'notification-api-key'
  properties: { value: notificationApiKey }
}

func kvRef(vaultUri string, name string) string => '@Microsoft.KeyVault(SecretUri=${vaultUri}secrets/${name}/)'

// ---- Function App (Flex Consumption) ---------------------------------------------------------------------
resource plan 'Microsoft.Web/serverfarms@2024-04-01' = {
  name: planName
  location: location
  kind: 'functionapp'
  sku: { tier: 'FlexConsumption', name: 'FC1' }
  properties: { reserved: true }
}

var baseSettings = [
  // Identity-based host storage connection (no keys).
  { name: 'AzureWebJobsStorage__accountName', value: storage.name }
  { name: 'AzureWebJobsStorage__credential', value: 'managedidentity' }
  // Identity-based Service Bus trigger connection.
  { name: 'ServiceBusConnection__fullyQualifiedNamespace', value: '${sb.name}.servicebus.windows.net' }
  { name: 'ServiceBusConnection__credential', value: 'managedidentity' }
  { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: appInsights.properties.ConnectionString }
  { name: 'APPLICATIONINSIGHTS_AUTHENTICATION_STRING', value: 'Authorization=AAD' }
  // App code (identity-based clients in services/queues.py and services/config_store.py)
  { name: 'ENVIRONMENT', value: 'azure' }
  { name: 'STORAGE_ACCOUNT_NAME', value: storage.name }
  { name: 'SERVICE_BUS_NAMESPACE', value: '${sb.name}.servicebus.windows.net' }
  { name: 'SERVICE_BUS_QUEUE_NAME', value: sbQueue }
  { name: 'SERVICE_BUS_MAX_DELIVERY_COUNT', value: string(serviceBusMaxDeliveryCount) }
  { name: 'INGEST_QUEUE_NAME', value: ingestQueue }
  { name: 'NOTIFICATION_QUEUE_NAME', value: notifyQueue }
  { name: 'QUEUE_MAX_DEQUEUE_COUNT', value: string(storageQueueMaxDequeueCount) }
  { name: 'SEARCH_SCHEDULE', value: searchSchedule }
  { name: 'MAINTENANCE_SCHEDULE', value: maintenanceSchedule }
  { name: 'BRAVE_RESULTS_PER_QUERY', value: string(braveResultsPerQuery) }
  { name: 'SEARCH_MAX_NEW_JOBS_PER_RUN', value: string(searchMaxNewJobsPerRun) }
  { name: 'FIRECRAWL_LIMIT_PER_DAY', value: string(firecrawlLimitPerDay) }
  { name: 'FIRECRAWL_LIMIT_PER_WEEK', value: string(firecrawlLimitPerWeek) }
  { name: 'FIRECRAWL_LIMIT_PER_MONTH', value: string(firecrawlLimitPerMonth) }
  { name: 'NOTIFICATION_PROVIDER', value: notificationProvider }
  { name: 'NOTIFICATION_TARGET', value: notificationTarget }
  { name: 'MATCH_NOTIFICATION_THRESHOLD', value: string(matchNotificationThreshold) }
  { name: 'CONFIG_BLOB_CONTAINER', value: 'config' }
  // Secrets via Key Vault references
  { name: 'BRAVE_API_KEY', value: kvRef(kv.properties.vaultUri, 'brave-api-key') }
  { name: 'FIRECRAWL_API_KEY', value: kvRef(kv.properties.vaultUri, 'firecrawl-api-key') }
  { name: 'GEMINI_API_KEY', value: kvRef(kv.properties.vaultUri, 'gemini-api-key') }
  { name: 'DATABASE_CONNECTION_STRING', value: kvRef(kv.properties.vaultUri, 'database-connection-string') }
]
var notifySetting = empty(notificationApiKey) ? [] : [
  { name: 'NOTIFICATION_API_KEY', value: kvRef(kv.properties.vaultUri, 'notification-api-key') }
]

resource func 'Microsoft.Web/sites@2024-04-01' = {
  name: funcName
  location: location
  kind: 'functionapp,linux'
  identity: { type: 'SystemAssigned' }
  properties: {
    serverFarmId: plan.id
    httpsOnly: true
    keyVaultReferenceIdentity: 'SystemAssigned'
    functionAppConfig: {
      deployment: {
        storage: {
          type: 'blobContainer'
          value: '${storage.properties.primaryEndpoints.blob}${deployContainer}'
          authentication: { type: 'SystemAssignedIdentity' }
        }
      }
      scaleAndConcurrency: {
        maximumInstanceCount: maxInstanceCount
        instanceMemoryMB: instanceMemoryMB
      }
      runtime: { name: 'python', version: pythonVersion }
    }
    siteConfig: {
      minTlsVersion: '1.2'
      ftpsState: 'Disabled'
      appSettings: concat(baseSettings, notifySetting)
    }
  }
  dependsOn: [secBrave, secFirecrawl, secGemini, secDb, packageContainer, configContainer]
}

// ---- RBAC for the Function App's managed identity -------------------------------------------------------
resource raBlob 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storage.id, func.id, roles.storageBlobOwner)
  scope: storage
  properties: { principalId: func.identity.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.storageBlobOwner) }
}
resource raQueue 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storage.id, func.id, roles.storageQueueContributor)
  scope: storage
  properties: { principalId: func.identity.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.storageQueueContributor) }
}
resource raTable 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storage.id, func.id, roles.storageTableContributor)
  scope: storage
  properties: { principalId: func.identity.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.storageTableContributor) }
}
resource raSb 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(sb.id, func.id, roles.sbDataOwner)
  scope: sb
  properties: { principalId: func.identity.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.sbDataOwner) }
}
resource raKv 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(kv.id, func.id, roles.kvSecretsUser)
  scope: kv
  properties: { principalId: func.identity.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.kvSecretsUser) }
}
resource raAi 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(appInsights.id, func.id, roles.monitoringMetricsPublisher)
  scope: appInsights
  properties: { principalId: func.identity.principalId, principalType: 'ServicePrincipal', roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.monitoringMetricsPublisher) }
}

// Optional: the human operator can edit config blobs, read secrets, and inspect queues.
resource raAdminBlob 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(adminPrincipalId)) {
  name: guid(storage.id, adminPrincipalId, roles.storageBlobOwner)
  scope: storage
  properties: { principalId: adminPrincipalId, roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.storageBlobOwner) }
}
resource raAdminKv 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(adminPrincipalId)) {
  name: guid(kv.id, adminPrincipalId, roles.kvSecretsOfficer)
  scope: kv
  properties: { principalId: adminPrincipalId, roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.kvSecretsOfficer) }
}

// ---- alerts: dead letters & failures ---------------------------------------------------------------------
resource alertDlq 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: '${namePrefix}-dead-letters'
  location: 'global'
  properties: {
    description: 'Messages are in the scraped-jobs dead-letter queue: evaluation is failing permanently.'
    severity: 2
    enabled: true
    scopes: [sb.id]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          name: 'dlq'
          metricName: 'DeadletteredMessages'
          operator: 'GreaterThan'
          threshold: 0
          timeAggregation: 'Maximum'
          criterionType: 'StaticThresholdCriterion'
        }
      ]
    }
  }
}

output functionAppName string = func.name
output functionAppHostname string = func.properties.defaultHostName
output storageAccountName string = storage.name
output serviceBusNamespace string = '${sb.name}.servicebus.windows.net'
output keyVaultName string = kv.name
output postgresHost string = pg.properties.fullyQualifiedDomainName
output appInsightsName string = appInsights.name

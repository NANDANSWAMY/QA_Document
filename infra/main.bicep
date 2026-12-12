// Document Q&A on Azure. Written as code only; not deployed. See infra/README.md for the reasoning.
//
// Shape: an API container app and a worker container app in one Container Apps environment.
// Uploaded files go to Blob Storage, indexing jobs to a Storage Queue (the worker scales on its
// length, down to zero), and documents, passages and full-text search live in PostgreSQL.
// Everything authenticates with one user-assigned managed identity: no keys or passwords.

targetScope = 'resourceGroup'

@description('Short name used in every resource name.')
@minLength(3)
@maxLength(12)
param appName string = 'docqa'

param location string = resourceGroup().location

@allowed(['dev', 'prod'])
param environment string = 'dev'

@description('Container image tag pushed to the registry by CI.')
param imageTag string = 'latest'

@description('Object id of the Entra group that administers the database (for people, not the app).')
param dbAdminGroupObjectId string

@description('Display name of that Entra group.')
param dbAdminGroupName string

var suffix = uniqueString(resourceGroup().id, appName)
var isProd = environment == 'prod'
var tags = { app: appName, environment: environment }

// ------------------------------------------------------------ identity and secrets

resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: 'id-${appName}-${environment}'
  location: location
  tags: tags
}

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'kv-${appName}-${take(suffix, 8)}'
  location: location
  tags: tags
  properties: {
    tenantId: tenant().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    enablePurgeProtection: isProd ? true : null
    softDeleteRetentionInDays: 30
  }
}
// Holds only optional settings such as the LLM endpoint key, if the LLM answerer is turned on.

// ------------------------------------------------------------ monitoring

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-${appName}-${environment}'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: isProd ? 90 : 30
  }
}

resource insights 'Microsoft.Insights/components@2020-02-02' = {
  name: 'appi-${appName}-${environment}'
  location: location
  tags: tags
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: logs.id
  }
}

// ------------------------------------------------------------ storage: files and job queue

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: 'st${appName}${take(suffix, 10)}'
  location: location
  tags: tags
  sku: { name: isProd ? 'Standard_ZRS' : 'Standard_LRS' }
  kind: 'StorageV2'
  properties: {
    minimumTlsVersion: 'TLS1_2'
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false          // identity only
    supportsHttpsTrafficOnly: true
  }
}

resource blobService 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
  properties: {
    deleteRetentionPolicy: { enabled: true, days: 14 }
    isVersioningEnabled: true            // an overwritten or deleted original can be recovered
  }
}

resource documentsContainer 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobService
  name: 'documents'                      // content-addressed: blob name is the file's SHA-256
}

resource queueService 'Microsoft.Storage/storageAccounts/queueServices@2023-05-01' = {
  parent: storage
  name: 'default'
}

resource indexQueue 'Microsoft.Storage/storageAccounts/queueServices/queues@2023-05-01' = {
  parent: queueService
  name: 'index-jobs'                     // visibility timeout plays the role of the job lease
}

// ------------------------------------------------------------ database and search

resource postgres 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: 'psql-${appName}-${take(suffix, 8)}'
  location: location
  tags: tags
  sku: isProd
    ? { name: 'Standard_D2ds_v5', tier: 'GeneralPurpose' }
    : { name: 'Standard_B1ms', tier: 'Burstable' }
  properties: {
    version: '16'
    storage: { storageSizeGB: 32, autoGrow: 'Enabled' }
    backup: { backupRetentionDays: isProd ? 35 : 7, geoRedundantBackup: 'Disabled' }
    highAvailability: { mode: isProd ? 'ZoneRedundant' : 'Disabled' }
    authConfig: {
      activeDirectoryAuth: 'Enabled'
      passwordAuth: 'Disabled'           // Entra ID only, so there is no password to leak
      tenantId: tenant().tenantId
    }
  }
}

resource postgresDb 'Microsoft.DBforPostgreSQL/flexibleServers/databases@2024-08-01' = {
  parent: postgres
  name: 'docqa'
  properties: { charset: 'UTF8', collation: 'en_US.utf8' }
}

resource postgresAdminGroup 'Microsoft.DBforPostgreSQL/flexibleServers/administrators@2024-08-01' = {
  parent: postgres
  name: dbAdminGroupObjectId
  properties: {
    principalType: 'Group'
    principalName: dbAdminGroupName
    tenantId: tenant().tenantId
  }
}

resource postgresAppIdentity 'Microsoft.DBforPostgreSQL/flexibleServers/administrators@2024-08-01' = {
  parent: postgres
  name: identity.properties.principalId
  properties: {
    principalType: 'ServicePrincipal'
    principalName: identity.name
    tenantId: tenant().tenantId
  }
  dependsOn: [postgresAdminGroup]        // the server accepts one administrator change at a time
}
// Simplification: the app identity is a database administrator so it can run migrations.
// In production, migrations would run from CI and the app would get a least-privilege role.

resource allowAzureServices 'Microsoft.DBforPostgreSQL/flexibleServers/firewallRules@2024-08-01' = {
  parent: postgres
  name: 'AllowAzureServices'
  properties: { startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }
}
// For production this would be replaced by VNet integration and a private endpoint (see README).

// ------------------------------------------------------------ container registry

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' = {
  name: 'cr${appName}${take(suffix, 10)}'
  location: location
  tags: tags
  sku: { name: 'Basic' }
  properties: { adminUserEnabled: false }
}

// ------------------------------------------------------------ role assignments for the app

var roles = {
  blobDataContributor: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
  queueDataContributor: '974c5e8b-45b9-4653-ba55-5f855dd0fb88'
  keyVaultSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
}

resource blobRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: storage
  name: guid(storage.id, identity.id, roles.blobDataContributor)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.blobDataContributor)
  }
}

resource queueRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: storage
  name: guid(storage.id, identity.id, roles.queueDataContributor)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.queueDataContributor)
  }
}

resource vaultRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: vault
  name: guid(vault.id, identity.id, roles.keyVaultSecretsUser)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.keyVaultSecretsUser)
  }
}

resource acrRole 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: registry
  name: guid(registry.id, identity.id, roles.acrPull)
  properties: {
    principalId: identity.properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull)
  }
}

// ------------------------------------------------------------ container apps

resource appEnv 'Microsoft.App/managedEnvironments@2024-03-01' = {
  name: 'cae-${appName}-${environment}'
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'log-analytics'
      logAnalyticsConfiguration: {
        customerId: logs.properties.customerId
        sharedKey: logs.listKeys().primarySharedKey
      }
    }
    zoneRedundant: false
  }
}

var image = '${registry.properties.loginServer}/${appName}:${imageTag}'

var commonEnv = [
  { name: 'DOCQA_STORE', value: 'azure' }
  { name: 'DOCQA_BLOB_URL', value: '${storage.properties.primaryEndpoints.blob}${documentsContainer.name}' }
  { name: 'DOCQA_QUEUE_URL', value: '${storage.properties.primaryEndpoints.queue}${indexQueue.name}' }
  { name: 'DOCQA_PG_HOST', value: postgres.properties.fullyQualifiedDomainName }
  { name: 'DOCQA_PG_DATABASE', value: postgresDb.name }
  { name: 'DOCQA_PG_USER', value: identity.name }
  { name: 'DOCQA_RETRIEVER', value: 'postgres-fts' }
  { name: 'DOCQA_ANSWERER', value: 'extractive' }
  { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
  { name: 'APPLICATIONINSIGHTS_CONNECTION_STRING', value: insights.properties.ConnectionString }
]

resource api 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'ca-${appName}-api'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    managedEnvironmentId: appEnv.id
    configuration: {
      ingress: {
        external: true
        targetPort: 8000
        transport: 'http'
        allowInsecure: false
      }
      registries: [{ server: registry.properties.loginServer, identity: identity.id }]
    }
    template: {
      containers: [
        {
          name: 'api'
          image: image
          resources: { cpu: json('0.5'), memory: '1Gi' }
          env: commonEnv
          probes: [
            { type: 'Readiness', httpGet: { path: '/api/health', port: 8000 }, periodSeconds: 10 }
            { type: 'Liveness', httpGet: { path: '/api/health', port: 8000 }, periodSeconds: 30 }
          ]
        }
      ]
      scale: {
        minReplicas: isProd ? 2 : 1      // keep answers fast: no cold start for the API
        maxReplicas: isProd ? 5 : 2
        rules: [{ name: 'http', http: { metadata: { concurrentRequests: '50' } } }]
      }
    }
  }
  dependsOn: [acrRole, blobRole, queueRole, vaultRole, postgresAppIdentity]
}

resource worker 'Microsoft.App/containerApps@2024-03-01' = {
  name: 'ca-${appName}-worker'
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identity.id}': {} }
  }
  properties: {
    managedEnvironmentId: appEnv.id
    configuration: {
      registries: [{ server: registry.properties.loginServer, identity: identity.id }]
    }
    template: {
      containers: [
        {
          name: 'worker'
          image: image
          command: ['python', '-m', 'app.worker']
          resources: { cpu: json('1.0'), memory: '2Gi' }
          env: commonEnv
        }
      ]
      scale: {
        minReplicas: 0                   // no jobs, no cost
        maxReplicas: 4
        rules: [
          {
            name: 'index-queue'
            azureQueue: {
              accountName: storage.name
              queueName: indexQueue.name
              queueLength: 5
              identity: identity.id
            }
          }
        ]
      }
    }
  }
  dependsOn: [acrRole, blobRole, queueRole, vaultRole, postgresAppIdentity]
}

output apiUrl string = 'https://${api.properties.configuration.ingress.fqdn}'
output registryLoginServer string = registry.properties.loginServer
output identityClientId string = identity.properties.clientId

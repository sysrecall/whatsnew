using './main.bicep'

param namePrefix = 'jobpipe'
param notificationProvider = 'ntfy'
param notificationTarget = 'my-private-topic-name'
param matchNotificationThreshold = 85
param maxInstanceCount = 10
param serviceBusSku = 'Basic'

// Secrets are read from the environment at deploy time (see infrastructure/deploy.sh); never commit values.
param braveApiKey = readEnvironmentVariable('BRAVE_API_KEY')
param firecrawlApiKey = readEnvironmentVariable('FIRECRAWL_API_KEY')
param geminiApiKey = readEnvironmentVariable('GEMINI_API_KEY')
param postgresAdminPassword = readEnvironmentVariable('POSTGRES_ADMIN_PASSWORD')
param notificationApiKey = readEnvironmentVariable('NOTIFICATION_API_KEY', '')

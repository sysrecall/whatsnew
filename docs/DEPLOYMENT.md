# Deploying to Azure

## What gets created (`infrastructure/main.bicep`)

Function App (Flex Consumption, Python 3.12, system-assigned identity) · Storage account (queues `job-urls`, `job-notifications` + poison queues, blob containers `config` and `app-package`) · Service Bus namespace + queue `scraped-jobs` (lock 5 min, max delivery 5, dead-lettering on) · PostgreSQL Flexible Server 16 (B1ms) + database · Key Vault (RBAC) with all secrets · Log Analytics + Application Insights · RBAC role assignments · metric alert on dead-lettered messages.

## One-time prerequisites

```bash
az login
az account set --subscription <id>
# Azure Functions Core Tools v4 (func) and Python 3.12 locally
```

## Deploy

```bash
export BRAVE_API_KEY=... FIRECRAWL_API_KEY=... GEMINI_API_KEY=... POSTGRES_ADMIN_PASSWORD='<long random>'
export NOTIFICATION_API_KEY=...          # optional (ntfy token / Pushover app token / Telegram bot token)

cp infrastructure/main.bicepparam.example infrastructure/main.bicepparam   # set notificationTarget, thresholds, caps
cp config/profile.example.json config/profile.json                          # then edit with your real profile
cp config/search_queries.example.json config/search_queries.json

./infrastructure/deploy.sh <resource-group> <location>
```

The script: creates the resource group → deploys Bicep → opens a temporary DB firewall rule for your IP, runs `scripts/migrate.py`, removes the rule → uploads the config blobs **only if absent** (never overwrites your later edits) → `func azure functionapp publish`.

Manual equivalents if you prefer: `az deployment group create -g <rg> -f infrastructure/main.bicep -p infrastructure/main.bicepparam`, `DATABASE_CONNECTION_STRING=… python scripts/migrate.py`, `func azure functionapp publish <app> --python`.

Pass `adminPrincipalId` (your Entra object id: `az ad signed-in-user show --query id -o tsv`) so *you* can edit config blobs and read Key Vault secrets.

## After deploying

1. **Smoke test:** Portal → Function App → `search_jobs` → *Code + Test* → *Test/Run*; then watch Application Insights → *Live metrics*, or the KQL in `docs/OBSERVABILITY.md`.
2. **Edit config live:** `az storage blob upload --auth-mode login --account-name <storage> -c config -n profile.json -f config/profile.json --overwrite`.
3. **Tune cost/concurrency:** `maxInstanceCount`, `host.json` (`queues.batchSize`, `serviceBus.maxConcurrentCalls`), `FIRECRAWL_MIN_INTERVAL_SECONDS`, `GEMINI_MIN_INTERVAL_SECONDS`, `SEARCH_MAX_NEW_JOBS_PER_RUN`. Keep `maxInstanceCount × DB_POOL_MAX_SIZE` below the PostgreSQL connection limit (~50 on B1ms).
4. **Alerts:** attach an Action Group (email/SMS) to the dead-letter alert.

## Changing behaviour that must match infrastructure

`SERVICE_BUS_MAX_DELIVERY_COUNT` ↔ queue `maxDeliveryCount` (Bicep `serviceBusMaxDeliveryCount`) and `QUEUE_MAX_DEQUEUE_COUNT` ↔ `host.json` `maxDequeueCount` are kept in sync by the Bicep parameters; `host.json` must be edited by hand if you change the latter. Service Bus `lockDuration` must exceed worst-case evaluation time (`GEMINI_TIMEOUT_SECONDS × GEMINI_MAX_ATTEMPTS` plus margin); `host.json` `maxAutoLockRenewalDuration` (10 min) extends the lock while a call runs.

## Hardening checklist (recommended before relying on it)

* PostgreSQL: replace the *AllowAzureServices* firewall rule with a VNet-integrated Function App + private endpoint, or Entra authentication with the Function App's managed identity.
* Key Vault / Storage / Service Bus: private endpoints + `publicNetworkAccess: Disabled` once the Function App is VNet-integrated (Flex Consumption supports it).
* Keep `postgresAdminPassword` in your own secret store; rotate via Key Vault (new secret version; the Function App picks it up on its next reference refresh/restart).
* Enable purge protection on Key Vault if this will hold anything you can't recreate.

## Tear down

`az group delete -n <resource-group>` (Key Vault soft-delete retains secrets 7 days; purge if re-deploying with the same name).

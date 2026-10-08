# Environment variables

All settings are Function App application settings (`local.settings.json` locally). **Secrets** (🔒) are stored in Key Vault in Azure and referenced by the Function App; never commit them.

## Required

| Variable | Used by | Notes |
|---|---|---|
| 🔒 `BRAVE_API_KEY` | search | |
| 🔒 `FIRECRAWL_API_KEY` | scrape | |
| 🔒 `GEMINI_API_KEY` | evaluate | |
| 🔒 `DATABASE_CONNECTION_STRING` | all | `postgresql://user:pass@host:5432/db?sslmode=require` |
| `AZURE_STORAGE_CONNECTION_STRING` *or* `STORAGE_ACCOUNT_NAME` | all | Connection string for local/Azurite; account name ⇒ managed identity in Azure. |
| `AzureWebJobsStorage` (+ `__accountName`/`__credential` in Azure) | host | Functions host storage (triggers). |
| `ServiceBusConnection` (+ `__fullyQualifiedNamespace`/`__credential` in Azure) | evaluate trigger | Trigger connection. |
| `SERVICE_BUS_CONNECTION_STRING` *or* `SERVICE_BUS_NAMESPACE` | scrape | Publisher. Alias `AZURE_SERVICE_BUS_CONNECTION_STRING` accepted. |
| `SERVICE_BUS_QUEUE_NAME` | scrape, evaluate | default `scraped-jobs` |
| `PROFILE_PATH` *or* blob `config/profile.json` | evaluate | See *Config store*. |
| `SEARCH_QUERIES_PATH` *or* `JOB_SEARCH_QUERIES` *or* blob `config/search_queries.json` | search | |

## Schedules and switches

| Variable | Default | Notes |
|---|---|---|
| `SEARCH_SCHEDULE` | `0 */30 * * * *` | NCRONTAB (6 fields). |
| `MAINTENANCE_SCHEDULE` | `0 */15 * * * *` | |
| `SEARCH_ENABLED` | `true` | Kill-switch for search without redeploy. |

## Search (Brave)

| Variable | Default | Notes |
|---|---|---|
| `BRAVE_RESULTS_PER_QUERY` | 20 | Per-query `max_results` overrides. API max 20/request. |
| `BRAVE_MAX_PAGES` | 1 | Each page = 1 API request per query. |
| `BRAVE_FRESHNESS` | `pd` | `pd` 24h, `pw`, `pm`, `py`; empty disables. Per-query override. |
| `BRAVE_COUNTRY` | `us` | |
| `BRAVE_MIN_INTERVAL_SECONDS` | 1.1 | Pacing between requests (free plan = 1 req/s). |
| `BRAVE_MAX_ATTEMPTS` | 4 | Backoff retries. |
| `SEARCH_MAX_NEW_JOBS_PER_RUN` | 100 | Hard ceiling of new URLs enqueued per tick (0 = unlimited). |
| `FIRECRAWL_LIMIT_PER_DAY` | 100 | **Hard cap** on Firecrawl calls per UTC day (0 = no cap). Every HTTP attempt incl. retries counts. |
| `FIRECRAWL_LIMIT_PER_WEEK` | 0 | Cap per ISO week (Mon-Sun, UTC). 0 = no cap. |
| `FIRECRAWL_LIMIT_PER_MONTH` | 0 | Cap per UTC calendar month. 0 = no cap. The tightest active period wins. |
| `BRAVE_LIMIT_PER_DAY` / `_WEEK` / `_MONTH` | 0 | Same caps for Brave Search requests (0 = no cap). |
| `TITLE_EXCLUDE_KEYWORDS` | `senior,staff,principal,lead,sr.,founding` | From your `filter.go`. Empty string disables. Per-query override via `exclude_title_keywords`. |
| `SEARCH_BLOCKED_DOMAINS` / `SEARCH_ALLOWED_DOMAINS` | empty | Comma-separated. |

## Queues

| Variable | Default | Notes |
|---|---|---|
| `INGEST_QUEUE_NAME` | `job-urls` | Poison queue is `<name>-poison`. |
| `NOTIFICATION_QUEUE_NAME` | `job-notifications` | |
| `QUEUE_MAX_DEQUEUE_COUNT` | 5 | Must match `host.json` `extensions.queues.maxDequeueCount` (used only to label the final attempt in logs). |
| `SERVICE_BUS_MAX_DELIVERY_COUNT` | 5 | Must match the queue's `maxDeliveryCount` (Bicep param `serviceBusMaxDeliveryCount`). |
| `AUTO_CREATE_QUEUES` | `false` | Local dev only. |
| `MAX_SERVICEBUS_BODY_CHARS` | 120000 | Content beyond this is truncated in the message (full text stays in the database). |

## Scrape (Firecrawl)

| Variable | Default | Notes |
|---|---|---|
| `FIRECRAWL_TIMEOUT_MS` | 60000 | |
| `FIRECRAWL_MAX_AGE_MS` | 0 | Firecrawl cache age. 0 = always fresh. |
| `FIRECRAWL_MAX_ATTEMPTS` | 4 | In-process retries. |
| `FIRECRAWL_MIN_INTERVAL_SECONDS` | 0 | Per-instance spacing; use with `maxInstanceCount` to cap request rate. |
| `MIN_SCRAPED_CHARS` | 200 | Below this a scrape counts as failed (from `main.go`). |
| `MAX_CONTENT_CHARS` | 200000 | Cap on stored raw content. |
| `SCRAPE_LEASE_SECONDS` | 180 | Must exceed `FIRECRAWL_TIMEOUT_MS`. |
| `MAX_SCRAPE_ATTEMPTS` | 5 | Total attempts across deliveries before a job is left in `scrape_failed`. |

## Evaluate (Gemini)

| Variable | Default | Notes |
|---|---|---|
| `GEMINI_MODEL` | `gemini-3.6-flash` | Same as your `judge.go`. |
| `GEMINI_BASE_URL` | Interactions endpoint | |
| `GEMINI_TIMEOUT_SECONDS` | 120 | |
| `GEMINI_MAX_ATTEMPTS` | 3 | Per delivery (transient + invalid-output retries). Worst-case calls per job = this × `maxDeliveryCount`. |
| `GEMINI_TEMPERATURE` | 0.1 | |
| `GEMINI_MIN_INTERVAL_SECONDS` | 0 | Per-instance spacing. |
| `EVALUATOR_MAX_CONTENT_CHARS` | 40000 | Posting text sent to the model. |
| `EVALUATION_LEASE_SECONDS` | 600 | Keep ≥ Service Bus lock duration. |
| `PROMPT_PATH` | `prompts/job_evaluator.txt` | Version is read from the first line. |

## Scoring

`THRESHOLD_STRONG_MATCH` 85 · `THRESHOLD_MATCH` 70 · `THRESHOLD_MAYBE` 55 · `THRESHOLD_WEAK_MATCH` 40 · `MIN_CONFIDENCE_FOR_STRONG` 0.5. Must satisfy strong ≥ match ≥ maybe ≥ weak (validated at startup).

## Database, freshness

| Variable | Default | Notes |
|---|---|---|
| `DB_POOL_MAX_SIZE` | 3 | Per worker process. |
| `DB_CONNECT_TIMEOUT_SECONDS` | 10 | |
| `REQUEUE_STALE_AFTER_MINUTES` | 30 | A `queued` job with no progress for this long is re-enqueued. |
| `RESCRAPE_AFTER_DAYS` | 0 (off) | Re-scrape evaluated/closed/failed jobs older than this when search rediscovers them. |
| `EXPIRE_AFTER_DAYS` | 45 (0 = off) | `maintenance` marks old evaluated/failed jobs `expired`. |

## Notifications

| Variable | Default | Notes |
|---|---|---|
| `NOTIFICATION_PROVIDER` | `none` | `none` \| `ntfy` \| `pushover` \| `telegram` |
| 🔒 `NOTIFICATION_API_KEY` | | ntfy access token (optional) / Pushover **app token** / Telegram **bot token** |
| `NOTIFICATION_TARGET` | | ntfy **topic** / Pushover **user key** / Telegram **chat id** |
| `NOTIFICATION_SERVER` | `https://ntfy.sh` | Self-hosted ntfy. |
| `MATCH_NOTIFICATION_THRESHOLD` | 85 | Minimum final score. Also requires decision `match`/`strong_match`. |
| `NOTIFICATION_MAX_ATTEMPTS` | 5 | |

## Config store

| Variable | Default | Notes |
|---|---|---|
| `CONFIG_BLOB_CONTAINER` | `config` | |
| `PROFILE_BLOB` / `SEARCH_QUERIES_BLOB` | `profile.json` / `search_queries.json` | |
| `CONFIG_CACHE_TTL_SECONDS` | 300 | Edits to the blobs go live within this window; an invalid edit keeps the last good value and logs `config.reload_failed_using_cached`. |

## Profile schema (`config/profile.json`)

`about` (free text — paste your old `profile.md`), `skills`, `technologies`, `experience_years` (`{"python": 3}`), `education`, `current_location`, `target_locations`, `preferred_work_mode`, `work_authorization`, `visa_requirements`, `requires_visa_sponsorship`, `preferred_roles`, `excluded_roles` (title keywords → hard cap), `preferred_companies` (+5), `excluded_companies` (hard reject), `industries`, `minimum_salary`, `salary_currency`, `seniority_target`. Unknown keys are rejected so typos are caught.

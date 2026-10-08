# Job discovery & matching pipeline (Azure Functions)

Event-driven rebuild of the old SerpApi → Playwright → LLM script. Each stage is its own trigger, buffered by a queue, idempotent, and independently scalable.

```
Timer (30 min) ─▶ Brave ─▶ Storage Queue ─▶ Scraper (Firecrawl) ─▶ Service Bus ─▶ Evaluator (Gemini) ─▶ PostgreSQL
                                                                                                   └──▶ Notification queue ─▶ Phone
```

Full diagram, failure matrix, state machine and design rationale: **[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)**.
Settings: **[docs/ENVIRONMENT.md](docs/ENVIRONMENT.md)** · Deploying: **[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)** · Logs/KQL: **[docs/OBSERVABILITY.md](docs/OBSERVABILITY.md)**

## Layout

```
function_app.py            Azure Functions v2 entry point (registers 5 blueprints)
functions/                 thin triggers: search_jobs · scrape_job · evaluate_job · send_notification · maintenance
services/pipeline.py       the actual stage logic (dependency-injected; unit-testable without Azure)
services/                  brave_search · firecrawl · gemini · database · queues · notifications
                           deduplication · scoring · search_filter · config_store · container
models/                    job (queue messages, states) · evaluation (strict LLM schema) · candidate_profile · search_config
prompts/job_evaluator.txt  Gemini system prompt (versioned on line 1)
migrations/001_init.sql    schema + indexes     scripts/  migrate · reevaluate · dlq_replay · profile_from_markdown
config/*.example.json      profile + search queries (live copies are edited in Blob Storage, no redeploy)
infrastructure/            main.bicep · deploy.sh · Service Bus emulator config
tests/                     149 tests; external APIs mocked; DB tests run on real PostgreSQL
```

## Run it locally

Prerequisites: Python 3.12, [Azure Functions Core Tools v4](https://learn.microsoft.com/azure/azure-functions/functions-run-local), Docker.

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements-dev.txt

# 1. Local dependencies: Azurite (Storage Queues/Blobs) + PostgreSQL
docker compose up -d

# 2. Schema
export DATABASE_CONNECTION_STRING=postgresql://jobs:jobs@localhost:5432/jobs
python scripts/migrate.py

# 3. Config: copy and fill in. Add your real keys; keep the file out of git (already in .gitignore).
cp local.settings.json.example local.settings.json
cp config/profile.example.json config/profile.json                 # or: python scripts/profile_from_markdown.py profile.md > config/profile.json
cp config/search_queries.example.json config/search_queries.json

# 4. Service Bus - pick one:
#   (a) a real dev namespace (Basic tier ≈ pennies): create a queue `scraped-jobs` (lock 5 min, max delivery 5)
#       and put its connection string into BOTH ServiceBusConnection and SERVICE_BUS_CONNECTION_STRING; or
#   (b) the official emulator:  docker compose --profile servicebus up -d
#       ServiceBusConnection = SERVICE_BUS_CONNECTION_STRING =
#       "Endpoint=sb://localhost;SharedAccessKeyName=RootManageSharedAccessKey;SharedAccessKey=SAS_KEY_VALUE;UseDevelopmentEmulator=true;"

# 5. Start the host (all five functions)
func start
```

Run each stage on its own:

```bash
# A. Timer/search - don't wait 30 min; invoke it on demand
curl -X POST http://localhost:7071/admin/functions/search_jobs -H 'Content-Type: application/json' -d '{}'

# B. Queue-triggered scraper - drop a message on the ingest queue (or let A do it)
#    Azure Storage Explorer → Azurite → queues → job-urls, body (JSON):
#    {"job_id":"…","url":"https://example.com/jobs/1","normalized_url":"https://example.com/jobs/1","search_query":"test"}
#    The job row must exist; easiest is to let A create it.

# C. Service Bus-triggered evaluator - fires automatically when B publishes to `scraped-jobs`.
#    Re-run evaluation for stored jobs after editing your profile (no re-scrape):
python scripts/reevaluate.py --min-score 40 --dry-run
```

Watch a job end-to-end: `SELECT stage, event, detail FROM job_events WHERE job_id = '…' ORDER BY created_at;`

## Tests

```bash
pytest                                   # 119 tests, no network, no database
# + 30 integration/e2e tests on real PostgreSQL (same SQL that runs in production):
docker compose up -d postgres
docker compose exec postgres createdb -U jobs jobs_test
TEST_DATABASE_URL=postgresql://jobs:jobs@localhost:5432/jobs_test pytest   # wipes the `public` schema; the DB name must contain "test"
```

Covered: URL normalization · deduplication · Brave parsing/paging/retry · Firecrawl parsing/classification · Gemini schema conversion, strict validation, malformed output, repair retries, timeouts · prompt-injection handling · scoring and caps · notification thresholds and duplicate prevention · retry/backoff · queue message (de)serialization · lease races (threaded) · full-pipeline idempotency under redelivery and failure at every stage.

## Operating it

* **Edit your profile / queries without redeploying:** upload `config/profile.json` / `config/search_queries.json` to the `config` blob container; live within 5 minutes.
* **Re-evaluate after a profile change:** `python scripts/reevaluate.py`.
* **Inspect / replay dead letters:** `python scripts/dlq_replay.py` [`--replay`].
* **Pause searching:** set `SEARCH_ENABLED=false`.

## Known limits (be aware)

* The Bicep template compiles with Bicep 0.48 but has **not been deployed** in a live subscription from here; expect to iterate on the first `deploy.sh`.
* Gemini calls reuse the endpoint/payload shape from your working `judge.go`. The *response schema* is new and is converted to a conservative subset; I could not call the live API from here, so run a few real postings first and watch `gemini.invalid_output` events.
* Dead-lettering relies on `maxDeliveryCount` (the stable Python Service Bus trigger can't settle messages explicitly). Failure reasons are always stored in `jobs.last_error` / `job_events`.
* Brave is a general web index, not a job board: expect some non-posting pages; they are scored low (the evaluator is told to flag them) rather than hard-filtered.

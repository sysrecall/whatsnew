# Architecture

## Data flow

```mermaid
flowchart TD
    T["⏱ search_jobs<br/>Timer · every 30 min"] -->|"per configured query"| B["Brave Search API"]
    B -->|"hits"| F["filter titles · validate + normalize URL<br/>in-run dedupe"]
    F -->|"claim_for_enqueue()<br/>INSERT … ON CONFLICT"| PG[("PostgreSQL<br/>jobs · evaluations<br/>notifications · job_events")]
    F -->|"only NEW / lost / retryable"| Q1[["Storage Queue<br/>job-urls"]]
    Q1 -.->|"> maxDequeueCount"| P1[["job-urls-poison"]]
    Q1 -->|"Queue trigger"| S["scrape_job"]
    S -->|"begin_scrape() lease"| PG
    S -->|"POST /v2/scrape"| FC["Firecrawl API"]
    S -->|"raw markdown saved"| PG
    S -->|"ScrapedJobMessage"| SB[["Service Bus queue<br/>scraped-jobs"]]
    SB -.->|"> maxDeliveryCount"| DLQ[["Dead-letter queue"]]
    SB -->|"Service Bus trigger"| E["evaluate_job"]
    E -->|"begin_evaluation() lease<br/>reuse identical content"| PG
    E -->|"structured JSON"| G["Gemini API"]
    E -->|"strict pydantic validation<br/>deterministic scoring"| E
    E -->|"evaluation + job + notification outbox<br/>ONE transaction"| PG
    E -->|"best effort"| Q2[["Storage Queue<br/>job-notifications"]]
    Q2 -->|"Queue trigger"| N["send_notification"]
    N -->|"claim outbox row"| PG
    N -->|"ntfy / Pushover / Telegram"| PH["📱 Phone"]
    M["⏱ maintenance<br/>Timer · 15 min"] -->|"re-enqueue lost work<br/>re-dispatch notifications<br/>expire old jobs"| PG
    M --> Q1
    M --> Q2
```

Five functions, one Function App, one deployable. Every arrow that crosses a queue is a buffer with its own retry policy, so each stage scales and fails independently.

| Function | Trigger | Concurrency knobs | Calls |
|---|---|---|---|
| `search_jobs` | Timer `SEARCH_SCHEDULE` | `BRAVE_MAX_PAGES`, `BRAVE_RESULTS_PER_QUERY`, `SEARCH_MAX_NEW_JOBS_PER_RUN`, `BRAVE_MIN_INTERVAL_SECONDS` | Brave |
| `scrape_job` | Storage Queue `job-urls` | `host.json` `queues.batchSize`/`newBatchThreshold`, `FIRECRAWL_MIN_INTERVAL_SECONDS`, Bicep `maxInstanceCount` | Firecrawl |
| `evaluate_job` | Service Bus `scraped-jobs` | `host.json` `serviceBus.maxConcurrentCalls`, `GEMINI_MIN_INTERVAL_SECONDS`, `maxInstanceCount` | Gemini |
| `send_notification` | Storage Queue `job-notifications` | very low volume | ntfy/Pushover/Telegram |
| `maintenance` | Timer `MAINTENANCE_SCHEDULE` | – | – |

Worst-case concurrent Gemini calls ≈ `maxInstanceCount × maxConcurrentCalls`; worst-case Firecrawl ≈ `maxInstanceCount × batchSize`. Set the Bicep instance cap and these two numbers from your API plan limits — that is the hard ceiling on spend and on database connections (`DB_POOL_MAX_SIZE` each).

## Reliability model

The same message **will** be delivered twice eventually. Correctness never relies on "exactly once"; it relies on three mechanisms:

1. **Deterministic identity.** `job_id = sha256(normalized_url)[:32]`. Every stage recomputes it; it is also the log correlation id, the Service Bus `correlation_id`, and (with the content hash) the Service Bus `message_id`.
2. **Leases in PostgreSQL.** A stage claims a job with a conditional `UPDATE … WHERE status IN (…) RETURNING`, stamping `*_lease_until = now() + N s` using the *database* clock. A concurrent duplicate sees a live lease (→ retry later) or a later state (→ skip). A crashed worker's lease expires and the job is retaken. Verified by a 3-thread race test against real Postgres.
3. **Unique constraints as the last line of defence.**
   `jobs.id` (one row per URL) · `evaluations(job_id, content_hash, profile_hash, prompt_version, model)` (one evaluation per input) · `notifications.job_id UNIQUE` (**at most one phone notification per job, ever**).

### Job state machine

```
new ─▶ queued ─▶ scraping ─▶ scraped ─▶ evaluation_queued ─▶ evaluating ─▶ evaluated ─▶ expired
 ▲        │          │  │         ▲                               │
 │        │          │  └▶ closed │ (404/410, or posting closed)  └▶ evaluation_failed ─(redelivery)─▶ evaluating
 │        │          └▶ scrape_failed ─(retry, attempt-capped)─▶ scraping
 └────────┴─ lost/stale message: discovery or maintenance resets to `new` and re-enqueues
```

`jobs.decision` (`strong_match | match | maybe | weak_match | reject`) is the *outcome*, kept separate from the pipeline *state* so "which strong matches are still open?" is a plain query. The state names you listed (`new`, `evaluated`, `strong_match`, `match`, `rejected`, `expired`, `closed`) map to `status` + `decision`.

### Failure handling per stage

| Failure | What happens |
|---|---|
| Brave 429/5xx/timeout | Exponential backoff with jitter, honours `Retry-After` (capped at 30 s). One failed query doesn't stop the others; if *all* fail the timer invocation fails visibly. |
| Enqueue to Storage Queue fails | Row stays `new`; the next run or `maintenance` re-enqueues. Nothing is lost. |
| Firecrawl 429/5xx/short page | Retried in-process (`FIRECRAWL_MAX_ATTEMPTS`), then the function raises → queue retries → after `maxDequeueCount` the message lands in `job-urls-poison`. Reason is in `jobs.last_error`. |
| Firecrawl 404/410 | Posting marked `closed`; message completes. |
| Firecrawl 402/403/400 | Permanent: recorded, attempts exhausted, message completes (no credit burn). |
| Service Bus publish fails after scrape | Content is already saved (`status=scraped`). Redelivery **resumes the hand-off from the database** — no second Firecrawl call. |
| Gemini timeout/5xx/429 | Retried in-process with backoff; if exhausted, raises → Service Bus redelivers. |
| Gemini returns bad JSON / violates schema | Up to `GEMINI_MAX_ATTEMPTS` with a repair note listing validation errors; then `LLMOutputError` → recorded in `jobs.last_error` + `job_events` → Service Bus redelivers → after `maxDeliveryCount` **dead-letter**. |
| Database down | `TransientError`; message is redelivered; all writes are idempotent. |
| Notification provider down | Logged + `notifications.status=failed`; **never raises**. `maintenance` re-dispatches (capped by `NOTIFICATION_MAX_ATTEMPTS`). |
| Worker crash mid-flight | Lease expires; redelivery or `maintenance` picks the job up. |

## Deduplication (three layers)

1. **URL** — `normalize_url`: scheme→https, lower-case host, strip `www.`, IDNA, drop fragments, tracking params (`utm_*`, `gclid`, `fbclid`, `ref`, `gh_src`, …), collapse `//`, strip trailing `/`, sort query params. Job-identifying params (`gh_jid`, `jk`, `id`, …) are deliberately kept. A URL already in the database is never re-enqueued by search.
2. **Content** — `content_hash` of whitespace/case-normalised text. Identical posting text under a different URL **reuses the stored evaluation** (no Gemini call).
3. **Posting** — `dedupe_key = sha1(company|title)` (suffixes like *Inc/LLC* and noise like *(Remote)* removed), detected after evaluation under a Postgres advisory lock; a sibling that already notified suppresses a second notification and sets `jobs.duplicate_of`.

Re-scraping old jobs: set `RESCRAPE_AFTER_DAYS` (>0). Disabled by default so Firecrawl credits aren't spent on stable postings.

## LLM evaluation

* Output schema: `models/evaluation.py` (`LLMEvaluation`). ~60 fields in 13 sections, **closed enums** everywhere, one 0-100 scale for every score, tri-state `yes|no|unknown` for facts (so "no visa info" can't silently become "no sponsorship"), `data_quality.inferred_fields` to separate fact from inference, `prompt_injection_detected` as a security signal. Beyond your sketch it adds: seniority fit, education fit, contract type, freshness/posting status, onsite days, candidate strengths/weaknesses, structured red flags and positive signals with evidence quotes, application difficulty, next step, hard blockers.
* The same pydantic model is converted to the (conservative) Gemini response schema **and** used to validate the reply, so the two cannot drift.
* **The model supplies evidence and sub-scores; the application owns the decision** (`services/scoring.py`). Weighted score from sub-dimensions, then hard caps: must-have not met → ≤40, incompatible work authorization → ≤30, location incompatible → ≤40, salary below minimum → ≤55, role too senior → ≤59, closed posting → 0, excluded company → 0, excluded role keyword → ≤20, scam indicator → ≤20, prompt injection in posting → ≤49, low confidence can't be `strong_match`. Thresholds are configuration. Every cap is recorded in `scoring.adjustments`.
* Prompt-injection defence: trusted instructions in `system_instruction`; profile/metadata as trusted JSON; the posting is sanitised (zero-width/Unicode-tag/control characters, HTML comments stripped, length-capped) and wrapped in a **per-request random boundary**; the model is told nothing inside is an instruction and must flag attempts. Even if the model were fooled, it can only move *scores* — caps, thresholds and actions are code. `store: false` keeps job/profile text out of Google's stored interactions.

## Why PostgreSQL

The pipeline's correctness is built from atomic claim/upsert primitives (`ON CONFLICT`, `UPDATE … RETURNING`, advisory locks, `FOR UPDATE SKIP LOCKED`) — natural in Postgres, awkward in key-value/document stores. The evaluation is stored whole as `JSONB` (re-evaluable and GIN-indexed) *and* projected into columns (`match_score`, `decision`, …) so ordinary SQL answers "show me strong matches this week". Azure Database for PostgreSQL Flexible Server Burstable B1ms is ≈ $13/month; Cosmos DB serverless would be cheaper at idle but loses ad-hoc querying and transactional uniqueness across containers. Connection note: B1ms allows ~50 connections; with `maxInstanceCount=10` and `DB_POOL_MAX_SIZE=3` the worst case is 30. Raise both together, or enable PgBouncer, before scaling out.

## Why Bicep (not Terraform)

Azure-only project; Bicep has no state file to host/lock, ships day-0 support for every resource used here (including Flex Consumption), and deploys with `az deployment`. The template compiles cleanly with Bicep 0.48 (`az bicep build`). Terraform is the better choice if you later span clouds.

## Secrets and identity

* Storage, Service Bus and Application Insights use **managed identity** — shared-key and SAS auth are disabled on the storage account and Service Bus (`allowSharedKeyAccess=false`, `disableLocalAuth=true`). No keys exist to leak.
* API keys and the DB connection string live in **Key Vault** (RBAC mode) and are surfaced to the app via Key Vault references.
* Config blobs (`profile.json`, `search_queries.json`) hold no secrets.

## Reuse of your existing Go code

| Existing | Disposition |
|---|---|
| `filter.go` title blacklist (`senior, staff, principal, lead, sr., founding`) | **Ported** to `services/search_filter.py` with the same default list, now configurable per query, matching on word boundaries (so “Leading Edge Labs” no longer matches `lead`). |
| `main.go` `minScrapedContent = 200` | **Ported** → `MIN_SCRAPED_CHARS` (treated as a retryable failure). |
| `main.go` attempt caps (`maxScrapeAttempts`, `maxJudgeAttempts`) | **Ported** → queue `maxDequeueCount`, Service Bus `maxDeliveryCount`, `MAX_SCRAPE_ATTEMPTS`. |
| `db.go` status lifecycle + “never redo what's judged” | **Evolved** → the `jobs.status` state machine + leases, in PostgreSQL. |
| `judge.go` Gemini Interactions call, 429/`Retry-After` backoff, structured `response_format` | **Ported** → `services/gemini.py` (same endpoint/payload shape; adds `system_instruction`, `store:false`, strict validation + repair retries). |
| `judge.go` prompt content (fit, matched/missing, blockers, talking points, “be direct, don't inflate”) | **Folded into** the richer schema/prompt (`recommendation`, `candidate_strengths`, `hard_blockers`; honesty rule kept verbatim in spirit). |
| `config.toml` queries / `profile.md` | **Replaced** by `config/search_queries.json` / `config/profile.json` (profile `about` field takes your markdown as-is: `scripts/profile_from_markdown.py`). |
| SerpApi (`search.go`), Playwright server (`package.json`, `scrape.go`), SQLite (`db.go`) | **Replaced** by Brave, Firecrawl, PostgreSQL. The Node/Playwright server is no longer needed. |

> **Language note.** The existing code is Go; the new implementation is Python (Azure Functions v2 model), as you chose, because Azure Functions has first-class Python bindings for every trigger used here. Go would have required a custom-handler shim. The Go files are not deleted — the project docs still contain them.

## Cost sketch (order of magnitude)

PostgreSQL B1ms ≈ $13/mo · Service Bus Basic ≈ pennies · Storage ≈ pennies · Key Vault ≈ pennies · Functions Flex Consumption within the free grant at this volume · Log Analytics: first 5 GB/mo free. The real spend is per-call: Brave (per query: 48 runs/day × queries), Firecrawl credits (per *new* URL only), Gemini (per *new, non-duplicate* posting). Dedup, `SEARCH_MAX_NEW_JOBS_PER_RUN`, the instance cap, and the **call budgets** are the cost controls.

### Call budgets (Firecrawl / Brave)
Before every outbound request the client atomically reserves a call in the `api_usage` table (day/week/month, UTC), shared by all instances, so the cap holds under scale-out. Retries each count. When spent: the client raises `BudgetExceededError` without calling the API; `search_jobs` stops discovering (new URLs are capped to remaining budget minus jobs already waiting); the scraper completes the message and leaves the job untouched (no attempt consumed); `maintenance` re-queues it after the period rolls over or the limit is raised. Gemini is not capped. Inspect with `python scripts/usage.py`.

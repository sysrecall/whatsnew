# Observability

Every log line is one JSON object with `event`, `stage`, and `job_id` (the correlation id, identical in every stage). Application Insights receives them as `traces`; query with `parse_json(message)`. The same story is also in PostgreSQL (`job_events`) so you can answer questions without App Insights.

```kusto
// Everything that happened to one job, in order
traces
| extend e = parse_json(message)
| where e.job_id == "<job_id>"
| project timestamp, stage = tostring(e.stage), event = tostring(e.event), e
| order by timestamp asc

// When was it discovered, by which query?   → event == "search.enqueued" (query, run_id, rank)
// Scraped OK? How long?                      → "scrape.succeeded" (duration_ms, chars, firecrawl_attempts)
// How many Gemini attempts?                  → "gemini.evaluated" / "gemini.invalid_output" (attempt, duration_ms, error)
// Why was it rejected?                       → "evaluate.saved" (score, decision, adjustments[])
// Was a notification sent / why not?         → "notify.sent" | "notify.not_sent" (reason) | "notify.failed"

// Dead-lettered or failing evaluations in the last day
traces
| extend e = parse_json(message)
| where e.event == "evaluate.failed" and timestamp > ago(1d)
| project timestamp, job_id = tostring(e.job_id), error = tostring(e.error), dl = tobool(e.will_dead_letter)

// Per-run search health
traces | extend e = parse_json(message) | where e.event == "search.run_done"
| project timestamp, raw = toint(e.raw), enqueued = toint(e.enqueued), dup = toint(e.duplicate_known), failed = toint(e.queries_failed)
```

SQL equivalents:

```sql
SELECT stage, event, detail, created_at FROM job_events WHERE job_id = '<job_id>' ORDER BY created_at;
SELECT status, count(*) FROM jobs GROUP BY 1;
SELECT title, company, match_score, decision, evaluated_at FROM job_matches
 WHERE decision IN ('strong_match','match') ORDER BY evaluated_at DESC LIMIT 20;
SELECT id, url, status, last_error FROM jobs WHERE status IN ('scrape_failed','evaluation_failed');
```

Event catalogue: `search.enqueued|query_done|run_done|query_failed|enqueue_failed` · `scrape.received|succeeded|failed_transient|failed_permanent|page_gone|skipped|handoff_resumed|published_to_service_bus` · `gemini.evaluated|invalid_output|transient_error|rate_limited` · `evaluate.received|saved|skipped|reused_existing|failed` · `notify.sent|not_sent|failed|skipped|enqueue_failed` · `maintenance.requeued|done`.

Alerts: Bicep creates a metric alert on `DeadletteredMessages > 0`. Suggested additions: a log alert on `search.run_done` with `queries_failed == queries`, and on absence of `search.run_done` for > 2 h.

Sampling: `host.json` samples telemetry but excludes `Request` and `Exception`; log `traces` are sampled too — raise `maxTelemetryItemsPerSecond` if you need every line.

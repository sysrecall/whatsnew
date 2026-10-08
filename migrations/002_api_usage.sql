-- 002_api_usage.sql : per-provider call counters used to enforce daily/weekly/monthly budgets.
-- One row per (provider, period, period_start); periods are UTC (week = ISO week starting Monday).
CREATE TABLE IF NOT EXISTS api_usage (
    provider      TEXT        NOT NULL,                 -- firecrawl | brave
    period        TEXT        NOT NULL CHECK (period IN ('day','week','month')),
    period_start  DATE        NOT NULL,
    calls         INTEGER     NOT NULL DEFAULT 0 CHECK (calls >= 0),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (provider, period, period_start)
);

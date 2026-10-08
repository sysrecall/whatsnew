-- 001_init.sql : core schema for the job discovery / matching pipeline (PostgreSQL 14+)
-- Idempotent: safe to run repeatedly (scripts/migrate.py also tracks applied versions).

CREATE TABLE IF NOT EXISTS jobs (
    -- Deterministic: first 32 hex chars of sha256(normalized_url). Doubles as the
    -- correlation id (job_id) that appears in every log line of every stage.
    id                      TEXT PRIMARY KEY,
    url                     TEXT NOT NULL,
    normalized_url          TEXT NOT NULL,
    url_domain              TEXT NOT NULL DEFAULT '',

    company                 TEXT,
    title                   TEXT NOT NULL DEFAULT '',
    location                TEXT,
    work_mode               TEXT,                       -- remote | hybrid | onsite | unknown
    description             TEXT,                       -- full raw scraped markdown (kept for re-evaluation)
    source                  TEXT NOT NULL DEFAULT 'brave',
    search_query            TEXT,
    search_location         TEXT,
    search_run_id           TEXT,

    status                  TEXT NOT NULL DEFAULT 'new',
    decision                TEXT,                       -- strong_match | match | maybe | weak_match | reject
    match_score             SMALLINT,
    current_evaluation_id   BIGINT,

    content_hash            TEXT,
    dedupe_key              TEXT,                       -- sha1(company|title), set after evaluation
    duplicate_of            TEXT REFERENCES jobs(id) ON DELETE SET NULL,
    scrape_metadata         JSONB NOT NULL DEFAULT '{}'::jsonb,

    seen_count              INTEGER NOT NULL DEFAULT 1,
    scrape_attempts         INTEGER NOT NULL DEFAULT 0,
    evaluation_attempts     INTEGER NOT NULL DEFAULT 0,
    scrape_lease_until      TIMESTAMPTZ,
    evaluation_lease_until  TIMESTAMPTZ,
    last_error              TEXT,
    last_error_at           TIMESTAMPTZ,

    discovered_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_seen_at            TIMESTAMPTZ NOT NULL DEFAULT now(),
    queued_at               TIMESTAMPTZ,
    scraped_at              TIMESTAMPTZ,
    evaluated_at            TIMESTAMPTZ,
    closed_at               TIMESTAMPTZ,
    created_at              TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at              TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT jobs_status_chk CHECK (status IN (
        'new','queued','scraping','scraped','evaluation_queued','evaluating','evaluated',
        'scrape_failed','evaluation_failed','closed','expired')),
    CONSTRAINT jobs_decision_chk CHECK (decision IS NULL OR decision IN (
        'strong_match','match','maybe','weak_match','reject')),
    CONSTRAINT jobs_score_chk CHECK (match_score IS NULL OR match_score BETWEEN 0 AND 100)
);

CREATE TABLE IF NOT EXISTS evaluations (
    id                  BIGSERIAL PRIMARY KEY,
    job_id              TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,

    -- Idempotency key: the same (job content, profile, prompt, model) is evaluated once.
    content_hash        TEXT NOT NULL,
    profile_hash        TEXT NOT NULL,
    prompt_version      TEXT NOT NULL,
    model               TEXT NOT NULL,

    match               BOOLEAN NOT NULL,
    match_score         SMALLINT NOT NULL CHECK (match_score BETWEEN 0 AND 100),
    confidence          REAL NOT NULL CHECK (confidence BETWEEN 0 AND 1),
    decision            TEXT NOT NULL CHECK (decision IN ('strong_match','match','maybe','weak_match','reject')),
    priority            TEXT NOT NULL,
    visa_result         TEXT,
    salary_result       TEXT,
    skills_match        SMALLINT,
    experience_match    SMALLINT,
    red_flags           JSONB NOT NULL DEFAULT '[]'::jsonb,
    positive_signals    JSONB NOT NULL DEFAULT '[]'::jsonb,
    reason              TEXT,
    attempts            SMALLINT NOT NULL DEFAULT 1,
    reused_from_job_id  TEXT,
    full_evaluation     JSONB NOT NULL,
    evaluated_at        TIMESTAMPTZ NOT NULL DEFAULT now(),

    CONSTRAINT evaluations_idem UNIQUE (job_id, content_hash, profile_hash, prompt_version, model)
);

CREATE TABLE IF NOT EXISTS notifications (
    id                   BIGSERIAL PRIMARY KEY,
    -- UNIQUE(job_id): at most one phone notification per job, ever. This is the
    -- duplicate-notification guard; everything else is best-effort around it.
    job_id               TEXT NOT NULL UNIQUE REFERENCES jobs(id) ON DELETE CASCADE,
    evaluation_id        BIGINT NOT NULL REFERENCES evaluations(id) ON DELETE CASCADE,
    provider             TEXT NOT NULL,
    status               TEXT NOT NULL DEFAULT 'pending'
                         CHECK (status IN ('pending','sending','sent','failed')),
    attempts             INTEGER NOT NULL DEFAULT 0,
    lease_until          TIMESTAMPTZ,
    provider_message_id  TEXT,
    last_error           TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT now(),
    sent_at              TIMESTAMPTZ,
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Lightweight audit trail that answers "what happened to this job and why?" even
-- without Application Insights (e.g. "notification suppressed: score 82 < 85").
CREATE TABLE IF NOT EXISTS job_events (
    id          BIGSERIAL PRIMARY KEY,
    job_id      TEXT NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    stage       TEXT NOT NULL,
    event       TEXT NOT NULL,
    detail      JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ---------------------------------------------------------------- indexes
CREATE INDEX IF NOT EXISTS idx_jobs_url                 ON jobs USING hash (url);
CREATE INDEX IF NOT EXISTS idx_jobs_normalized_url      ON jobs (normalized_url);
CREATE INDEX IF NOT EXISTS idx_jobs_company             ON jobs (lower(company));
CREATE INDEX IF NOT EXISTS idx_jobs_match_score         ON jobs (match_score DESC NULLS LAST);
CREATE INDEX IF NOT EXISTS idx_jobs_decision            ON jobs (decision) WHERE decision IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_jobs_discovered_at       ON jobs (discovered_at DESC);
CREATE INDEX IF NOT EXISTS idx_jobs_evaluated_at        ON jobs (evaluated_at DESC NULLS LAST);
CREATE INDEX IF NOT EXISTS idx_jobs_status_updated      ON jobs (status, updated_at);
CREATE INDEX IF NOT EXISTS idx_jobs_dedupe_key          ON jobs (dedupe_key) WHERE dedupe_key IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_jobs_content_hash        ON jobs (content_hash) WHERE content_hash IS NOT NULL;

CREATE INDEX IF NOT EXISTS idx_eval_job                 ON evaluations (job_id, evaluated_at DESC);
CREATE INDEX IF NOT EXISTS idx_eval_match_score         ON evaluations (match_score DESC);
CREATE INDEX IF NOT EXISTS idx_eval_decision            ON evaluations (decision);
CREATE INDEX IF NOT EXISTS idx_eval_evaluated_at        ON evaluations (evaluated_at DESC);
CREATE INDEX IF NOT EXISTS idx_eval_content_lookup      ON evaluations (content_hash, profile_hash, prompt_version, model);
CREATE INDEX IF NOT EXISTS idx_eval_full_gin            ON evaluations USING gin (full_evaluation jsonb_path_ops);

CREATE INDEX IF NOT EXISTS idx_notifications_status     ON notifications (status, updated_at);
CREATE INDEX IF NOT EXISTS idx_job_events_job           ON job_events (job_id, created_at);

-- Convenience view: each job with its current evaluation.
CREATE OR REPLACE VIEW job_matches AS
SELECT j.id, j.url, j.company, j.title, j.location, j.work_mode, j.status, j.decision,
       j.match_score, j.discovered_at, j.evaluated_at,
       e.confidence, e.visa_result, e.salary_result, e.reason, e.red_flags, e.positive_signals,
       n.status AS notification_status
FROM jobs j
LEFT JOIN evaluations e ON e.id = j.current_evaluation_id
LEFT JOIN notifications n ON n.job_id = j.id;

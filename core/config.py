"""Typed, validated settings loaded from environment variables.

Nothing here is a secret default. Secrets only ever come from the environment
(Function App settings, which in production are Key Vault references).
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Mapping

from core.errors import ConfigError

DEFAULT_TITLE_EXCLUDES = "senior,staff,principal,lead,sr.,founding"  # from the Go filter.go


def _bool(v: str | None, default: bool) -> bool:
    if v is None or v == "":
        return default
    return v.strip().lower() in {"1", "true", "yes", "on"}


def _int(v: str | None, default: int, name: str, minimum: int | None = None) -> int:
    if v is None or v.strip() == "":
        return default
    try:
        out = int(v)
    except ValueError as exc:
        raise ConfigError(f"{name} must be an integer, got {v!r}") from exc
    if minimum is not None and out < minimum:
        raise ConfigError(f"{name} must be >= {minimum}, got {out}")
    return out


def _float(v: str | None, default: float, name: str) -> float:
    if v is None or v.strip() == "":
        return default
    try:
        return float(v)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {v!r}") from exc


def _csv(v: str | None, default: str = "") -> tuple[str, ...]:
    raw = default if v is None else v
    return tuple(p.strip() for p in raw.split(",") if p.strip())


@dataclass(frozen=True)
class Settings:
    # --- Brave search -------------------------------------------------
    brave_api_key: str = ""
    brave_base_url: str = "https://api.search.brave.com/res/v1/web/search"
    brave_results_per_query: int = 20  # Brave max per request is 20
    brave_max_pages: int = 1  # pages (offset) per query; each page = 1 API call
    brave_freshness: str = "pd"  # pd=24h pw=week pm=month ; "" disables
    brave_country: str = "us"
    brave_min_interval_seconds: float = 1.1  # free plan = 1 request / second
    brave_max_attempts: int = 4
    search_max_new_jobs_per_run: int = 100  # hard cost ceiling per timer tick
    title_exclude_keywords: tuple[str, ...] = ()
    search_blocked_domains: tuple[str, ...] = ()
    search_allowed_domains: tuple[str, ...] = ()  # empty = allow all

    # --- Config store (queries/profile) -------------------------------
    config_blob_container: str = "config"
    search_queries_blob: str = "search_queries.json"
    profile_blob: str = "profile.json"
    job_search_queries_env: str = ""  # JOB_SEARCH_QUERIES (JSON) overrides the blob
    search_queries_path: str = ""  # local file fallback
    profile_path: str = ""  # local file fallback
    config_cache_ttl_seconds: int = 300

    # --- Azure messaging ----------------------------------------------
    storage_connection_string: str = ""  # AZURE_STORAGE_CONNECTION_STRING
    storage_account_name: str = ""  # identity-based alternative
    ingest_queue_name: str = "job-urls"
    notification_queue_name: str = "job-notifications"
    service_bus_connection_string: str = ""
    service_bus_namespace: str = ""  # fully-qualified, identity-based alternative
    service_bus_queue_name: str = "scraped-jobs"
    auto_create_queues: bool = False  # local dev convenience only
    max_servicebus_body_chars: int = 120_000  # SB message limit is 256 KB

    # --- Firecrawl ----------------------------------------------------
    firecrawl_api_key: str = ""
    firecrawl_base_url: str = "https://api.firecrawl.dev/v2/scrape"
    firecrawl_timeout_ms: int = 60_000
    firecrawl_max_age_ms: int = 0  # 0 = always fresh (job pages change/close)
    firecrawl_max_attempts: int = 4
    firecrawl_min_interval_seconds: float = 0.0  # per-instance spacing between calls
    # Hard call budgets (0 = unlimited). Every HTTP request counts, retries included. UTC periods;
    # week = ISO week (Monday start), month = calendar month.
    firecrawl_limit_per_day: int = 100
    firecrawl_limit_per_week: int = 0
    firecrawl_limit_per_month: int = 0
    brave_limit_per_day: int = 0
    brave_limit_per_week: int = 0
    brave_limit_per_month: int = 0
    min_scraped_chars: int = 200  # from main.go minScrapedContent
    max_content_chars: int = 200_000  # hard cap on stored raw content
    scrape_lease_seconds: int = 180
    max_scrape_attempts: int = 5

    # --- Gemini -------------------------------------------------------
    gemini_api_key: str = ""
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta/interactions"
    gemini_model: str = "gemini-3.6-flash"  # same default as the Go judge.go
    gemini_timeout_seconds: int = 120
    gemini_max_attempts: int = 3  # per message delivery (covers bad JSON + transient)
    gemini_temperature: float = 0.1
    gemini_min_interval_seconds: float = 0.0
    evaluator_max_content_chars: int = 40_000  # what is actually sent to the model
    evaluation_lease_seconds: int = 600
    prompt_path: str = "prompts/job_evaluator.txt"

    # --- Scoring ------------------------------------------------------
    threshold_strong_match: int = 85
    threshold_match: int = 70
    threshold_maybe: int = 55
    threshold_weak_match: int = 40
    min_confidence_for_strong: float = 0.5

    # --- Database -----------------------------------------------------
    database_connection_string: str = ""
    db_pool_max_size: int = 3
    db_connect_timeout_seconds: int = 10

    # --- Dedup / freshness --------------------------------------------
    requeue_stale_after_minutes: int = 30
    rescrape_after_days: int = 0  # 0 disables periodic re-scrape
    expire_after_days: int = 45  # 0 disables expiry

    # --- Notifications ------------------------------------------------
    notification_provider: str = "none"  # none | ntfy | pushover | telegram
    notification_api_key: str = ""
    notification_target: str = ""
    notification_server: str = "https://ntfy.sh"
    match_notification_threshold: int = 85
    notification_max_attempts: int = 5
    notification_lease_seconds: int = 120

    environment: str = "local"
    extra: Mapping[str, str] = field(default_factory=dict)

    # ------------------------------------------------------------------
    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> "Settings":
        e = os.environ if env is None else env
        g = e.get

        s = cls(
            brave_api_key=g("BRAVE_API_KEY", ""),
            brave_base_url=g("BRAVE_BASE_URL", cls.brave_base_url),
            brave_results_per_query=_int(g("BRAVE_RESULTS_PER_QUERY"), 20, "BRAVE_RESULTS_PER_QUERY", 1),
            brave_max_pages=_int(g("BRAVE_MAX_PAGES"), 1, "BRAVE_MAX_PAGES", 1),
            brave_freshness=g("BRAVE_FRESHNESS", "pd"),
            brave_country=g("BRAVE_COUNTRY", "us"),
            brave_min_interval_seconds=_float(g("BRAVE_MIN_INTERVAL_SECONDS"), 1.1, "BRAVE_MIN_INTERVAL_SECONDS"),
            brave_max_attempts=_int(g("BRAVE_MAX_ATTEMPTS"), 4, "BRAVE_MAX_ATTEMPTS", 1),
            search_max_new_jobs_per_run=_int(g("SEARCH_MAX_NEW_JOBS_PER_RUN"), 100, "SEARCH_MAX_NEW_JOBS_PER_RUN", 0),
            title_exclude_keywords=_csv(g("TITLE_EXCLUDE_KEYWORDS"), DEFAULT_TITLE_EXCLUDES),
            search_blocked_domains=_csv(g("SEARCH_BLOCKED_DOMAINS")),
            search_allowed_domains=_csv(g("SEARCH_ALLOWED_DOMAINS")),
            config_blob_container=g("CONFIG_BLOB_CONTAINER", "config"),
            search_queries_blob=g("SEARCH_QUERIES_BLOB", "search_queries.json"),
            profile_blob=g("PROFILE_BLOB", "profile.json"),
            job_search_queries_env=g("JOB_SEARCH_QUERIES", ""),
            search_queries_path=g("SEARCH_QUERIES_PATH", ""),
            profile_path=g("PROFILE_PATH", ""),
            config_cache_ttl_seconds=_int(g("CONFIG_CACHE_TTL_SECONDS"), 300, "CONFIG_CACHE_TTL_SECONDS", 0),
            storage_connection_string=g("AZURE_STORAGE_CONNECTION_STRING", ""),
            storage_account_name=g("STORAGE_ACCOUNT_NAME", ""),
            ingest_queue_name=g("INGEST_QUEUE_NAME", "job-urls"),
            notification_queue_name=g("NOTIFICATION_QUEUE_NAME", "job-notifications"),
            service_bus_connection_string=g("SERVICE_BUS_CONNECTION_STRING", g("AZURE_SERVICE_BUS_CONNECTION_STRING", "")),
            service_bus_namespace=g("SERVICE_BUS_NAMESPACE", ""),
            service_bus_queue_name=g("SERVICE_BUS_QUEUE_NAME", "scraped-jobs"),
            auto_create_queues=_bool(g("AUTO_CREATE_QUEUES"), False),
            max_servicebus_body_chars=_int(g("MAX_SERVICEBUS_BODY_CHARS"), 120_000, "MAX_SERVICEBUS_BODY_CHARS", 1000),
            firecrawl_api_key=g("FIRECRAWL_API_KEY", ""),
            firecrawl_base_url=g("FIRECRAWL_BASE_URL", cls.firecrawl_base_url),
            firecrawl_timeout_ms=_int(g("FIRECRAWL_TIMEOUT_MS"), 60_000, "FIRECRAWL_TIMEOUT_MS", 1000),
            firecrawl_max_age_ms=_int(g("FIRECRAWL_MAX_AGE_MS"), 0, "FIRECRAWL_MAX_AGE_MS", 0),
            firecrawl_max_attempts=_int(g("FIRECRAWL_MAX_ATTEMPTS"), 4, "FIRECRAWL_MAX_ATTEMPTS", 1),
            firecrawl_min_interval_seconds=_float(g("FIRECRAWL_MIN_INTERVAL_SECONDS"), 0.0, "FIRECRAWL_MIN_INTERVAL_SECONDS"),
            firecrawl_limit_per_day=_int(g("FIRECRAWL_LIMIT_PER_DAY"), 100, "FIRECRAWL_LIMIT_PER_DAY", 0),
            firecrawl_limit_per_week=_int(g("FIRECRAWL_LIMIT_PER_WEEK"), 0, "FIRECRAWL_LIMIT_PER_WEEK", 0),
            firecrawl_limit_per_month=_int(g("FIRECRAWL_LIMIT_PER_MONTH"), 0, "FIRECRAWL_LIMIT_PER_MONTH", 0),
            brave_limit_per_day=_int(g("BRAVE_LIMIT_PER_DAY"), 0, "BRAVE_LIMIT_PER_DAY", 0),
            brave_limit_per_week=_int(g("BRAVE_LIMIT_PER_WEEK"), 0, "BRAVE_LIMIT_PER_WEEK", 0),
            brave_limit_per_month=_int(g("BRAVE_LIMIT_PER_MONTH"), 0, "BRAVE_LIMIT_PER_MONTH", 0),
            min_scraped_chars=_int(g("MIN_SCRAPED_CHARS"), 200, "MIN_SCRAPED_CHARS", 0),
            max_content_chars=_int(g("MAX_CONTENT_CHARS"), 200_000, "MAX_CONTENT_CHARS", 1000),
            scrape_lease_seconds=_int(g("SCRAPE_LEASE_SECONDS"), 180, "SCRAPE_LEASE_SECONDS", 10),
            max_scrape_attempts=_int(g("MAX_SCRAPE_ATTEMPTS"), 5, "MAX_SCRAPE_ATTEMPTS", 1),
            gemini_api_key=g("GEMINI_API_KEY", ""),
            gemini_base_url=g("GEMINI_BASE_URL", cls.gemini_base_url),
            gemini_model=g("GEMINI_MODEL", "gemini-3.6-flash"),
            gemini_timeout_seconds=_int(g("GEMINI_TIMEOUT_SECONDS"), 120, "GEMINI_TIMEOUT_SECONDS", 5),
            gemini_max_attempts=_int(g("GEMINI_MAX_ATTEMPTS"), 3, "GEMINI_MAX_ATTEMPTS", 1),
            gemini_temperature=_float(g("GEMINI_TEMPERATURE"), 0.1, "GEMINI_TEMPERATURE"),
            gemini_min_interval_seconds=_float(g("GEMINI_MIN_INTERVAL_SECONDS"), 0.0, "GEMINI_MIN_INTERVAL_SECONDS"),
            evaluator_max_content_chars=_int(g("EVALUATOR_MAX_CONTENT_CHARS"), 40_000, "EVALUATOR_MAX_CONTENT_CHARS", 1000),
            evaluation_lease_seconds=_int(g("EVALUATION_LEASE_SECONDS"), 600, "EVALUATION_LEASE_SECONDS", 10),
            prompt_path=g("PROMPT_PATH", "prompts/job_evaluator.txt"),
            threshold_strong_match=_int(g("THRESHOLD_STRONG_MATCH"), 85, "THRESHOLD_STRONG_MATCH", 0),
            threshold_match=_int(g("THRESHOLD_MATCH"), 70, "THRESHOLD_MATCH", 0),
            threshold_maybe=_int(g("THRESHOLD_MAYBE"), 55, "THRESHOLD_MAYBE", 0),
            threshold_weak_match=_int(g("THRESHOLD_WEAK_MATCH"), 40, "THRESHOLD_WEAK_MATCH", 0),
            min_confidence_for_strong=_float(g("MIN_CONFIDENCE_FOR_STRONG"), 0.5, "MIN_CONFIDENCE_FOR_STRONG"),
            database_connection_string=g("DATABASE_CONNECTION_STRING", ""),
            db_pool_max_size=_int(g("DB_POOL_MAX_SIZE"), 3, "DB_POOL_MAX_SIZE", 1),
            db_connect_timeout_seconds=_int(g("DB_CONNECT_TIMEOUT_SECONDS"), 10, "DB_CONNECT_TIMEOUT_SECONDS", 1),
            requeue_stale_after_minutes=_int(g("REQUEUE_STALE_AFTER_MINUTES"), 30, "REQUEUE_STALE_AFTER_MINUTES", 1),
            rescrape_after_days=_int(g("RESCRAPE_AFTER_DAYS"), 0, "RESCRAPE_AFTER_DAYS", 0),
            expire_after_days=_int(g("EXPIRE_AFTER_DAYS"), 45, "EXPIRE_AFTER_DAYS", 0),
            notification_provider=g("NOTIFICATION_PROVIDER", "none").strip().lower(),
            notification_api_key=g("NOTIFICATION_API_KEY", ""),
            notification_target=g("NOTIFICATION_TARGET", ""),
            notification_server=g("NOTIFICATION_SERVER", "https://ntfy.sh"),
            match_notification_threshold=_int(g("MATCH_NOTIFICATION_THRESHOLD"), 85, "MATCH_NOTIFICATION_THRESHOLD", 0),
            notification_max_attempts=_int(g("NOTIFICATION_MAX_ATTEMPTS"), 5, "NOTIFICATION_MAX_ATTEMPTS", 1),
            notification_lease_seconds=_int(g("NOTIFICATION_LEASE_SECONDS"), 120, "NOTIFICATION_LEASE_SECONDS", 10),
            environment=g("ENVIRONMENT", "local"),
        )
        s.validate_thresholds()
        return s

    @property
    def firecrawl_limits(self) -> dict[str, int]:
        return {"day": self.firecrawl_limit_per_day, "week": self.firecrawl_limit_per_week,
                "month": self.firecrawl_limit_per_month}

    @property
    def brave_limits(self) -> dict[str, int]:
        return {"day": self.brave_limit_per_day, "week": self.brave_limit_per_week,
                "month": self.brave_limit_per_month}

    def validate_thresholds(self) -> None:
        t = (self.threshold_strong_match, self.threshold_match, self.threshold_maybe, self.threshold_weak_match)
        if not (t[0] >= t[1] >= t[2] >= t[3]):
            raise ConfigError("decision thresholds must satisfy strong >= match >= maybe >= weak_match")

    # ------------------------------------------------------------------
    def require(self, *names: str) -> None:
        """Fail fast with a clear message when a stage's required settings are missing."""
        missing = [n for n in names if not getattr(self, n)]
        if missing:
            raise ConfigError(f"missing required settings: {', '.join(missing)}")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings.from_env()


def reset_settings_cache() -> None:
    get_settings.cache_clear()

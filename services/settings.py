"""Typed application settings, read from environment / Function App settings.

Every tunable behaviour lives here so nothing is hard-coded in the stages.
Settings are read lazily and cached; tests call ``get_settings.cache_clear()``
after changing the environment.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache


def _str(name: str, default: str = "") -> str:
    value = os.environ.get(name)
    return default if value is None or value.strip() == "" else value.strip()


def _int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise ValueError(f"Setting {name} must be an integer, got {raw!r}") from exc


def _float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw)
    except ValueError as exc:
        raise ValueError(f"Setting {name} must be a number, got {raw!r}") from exc


def _bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _csv(name: str, default: str = "") -> tuple[str, ...]:
    raw = _str(name, default)
    return tuple(part.strip().lower() for part in raw.split(",") if part.strip())


# Taken from the original Go filter.go blacklist. Kept as the default so existing
# behaviour is preserved, but it is now configurable (TITLE_BLACKLIST).
DEFAULT_TITLE_BLACKLIST = "senior,staff,principal,lead,sr.,founding"

DEFAULT_BLOCKED_DOMAINS = (
    "youtube.com,facebook.com,instagram.com,x.com,twitter.com,tiktok.com,"
    "pinterest.com,wikipedia.org,quora.com"
)


@dataclass(frozen=True)
class Settings:
    # --- general -----------------------------------------------------------
    log_level: str = "INFO"

    # --- search scheduler --------------------------------------------------
    brave_api_key: str = ""
    brave_base_url: str = "https://api.search.brave.com/res/v1/web/search"
    brave_max_results_per_query: int = 20
    brave_freshness: str = "pd"  # pd=past day, pw, pm, py, "" for none
    brave_country: str = "us"
    brave_min_interval_seconds: float = 1.1  # free plan allows 1 request/second
    brave_max_retries: int = 4
    brave_timeout_seconds: float = 20.0
    job_search_queries: str = ""  # JSON array (env) - see models.search_config
    job_search_queries_path: str = ""  # optional local file fallback
    search_queries_per_run: int = 0  # 0 = run every query each time; N = rotate
    search_interval_minutes: int = 30  # used only for query rotation
    max_new_jobs_per_run: int = 50
    max_new_jobs_per_day: int = 300
    max_queue_backlog: int = 200  # skip search run if ingestion queue is this deep
    title_blacklist: tuple[str, ...] = ()
    blocked_domains: tuple[str, ...] = ()

    # --- dedup / lifecycle ---------------------------------------------------
    rescrape_after_days: int = 0  # 0 = never re-scrape a job that was already scraped
    retry_failed_after_hours: int = 6
    max_scrape_attempts: int = 3
    stuck_queued_after_minutes: int = 120
    job_expire_after_days: int = 30
    duplicate_detection_enabled: bool = True
    simhash_max_distance: int = 3
    duplicate_window_days: int = 30

    # --- storage / queues ------------------------------------------------------
    storage_connection_string: str = ""  # local/dev (Azurite or real key)
    storage_account_name: str = ""  # Azure: identity-based access
    job_url_queue_name: str = "job-urls"
    notification_queue_name: str = "job-notifications"
    config_container: str = "config"
    profile_blob_name: str = "candidate_profile.json"
    profile_path: str = ""  # local file fallback
    profile_cache_ttl_seconds: int = 300

    # --- scraper -----------------------------------------------------------------
    firecrawl_api_key: str = ""
    firecrawl_base_url: str = "https://api.firecrawl.dev/v2"
    firecrawl_timeout_seconds: float = 90.0
    firecrawl_max_retries: int = 3
    firecrawl_max_rps: float = 2.0  # per worker process
    firecrawl_max_age_ms: int = 86_400_000  # accept Firecrawl cache up to 1 day old
    min_scraped_content_chars: int = 200  # from the original Go scraper check
    max_content_chars: int = 50_000  # cap on content carried in the Service Bus message

    # --- service bus ---------------------------------------------------------------
    service_bus_connection_string: str = ""
    service_bus_namespace: str = ""  # fully qualified, identity-based access
    service_bus_queue_name: str = "scraped-jobs"
    service_bus_max_delivery_count: int = 5  # keep in sync with the queue definition

    # --- evaluator -----------------------------------------------------------------
    gemini_api_key: str = ""
    gemini_model: str = "gemini-3.6-flash"
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_timeout_seconds: float = 90.0
    gemini_http_max_retries: int = 3
    gemini_max_schema_attempts: int = 3
    gemini_max_rpm: int = 30  # per worker process
    gemini_temperature: float = 0.1
    gemini_max_output_tokens: int = 8192
    max_job_chars_for_llm: int = 30_000
    prompt_path: str = ""

    # --- scoring --------------------------------------------------------------------
    decision_strong_min: int = 85
    decision_match_min: int = 70
    decision_maybe_min: int = 55
    decision_weak_min: int = 40
    hard_blocker_score_cap: int = 40
    llm_score_weight: float = 0.5  # blend of LLM score and weighted component score

    # --- database -------------------------------------------------------------------
    database_connection_string: str = ""
    database_connect_timeout_seconds: int = 15

    # --- notifications ----------------------------------------------------------------
    notifications_enabled: bool = True
    notification_provider: str = ""  # ntfy | pushover | telegram | "" (disabled)
    notification_api_key: str = ""
    notification_target: str = ""
    ntfy_server: str = "https://ntfy.sh"
    match_notification_threshold: int = 85
    notification_min_confidence: float = 0.6
    notification_max_attempts: int = 5
    notification_dedup_window_days: int = 14

    extras: dict = field(default_factory=dict)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    storage_conn = _str("AZURE_STORAGE_CONNECTION_STRING") or _str("AzureWebJobsStorage")
    # "AzureWebJobsStorage" holds a connection string locally but is empty/absent in
    # Azure when identity-based (AzureWebJobsStorage__accountName is used instead).
    if storage_conn and "=" not in storage_conn:
        storage_conn = ""
    return Settings(
        log_level=_str("LOG_LEVEL", "INFO").upper(),
        brave_api_key=_str("BRAVE_API_KEY"),
        brave_base_url=_str("BRAVE_BASE_URL", Settings.brave_base_url),
        brave_max_results_per_query=_int("BRAVE_MAX_RESULTS_PER_QUERY", 20),
        brave_freshness=_str("BRAVE_FRESHNESS", "pd"),
        brave_country=_str("BRAVE_COUNTRY", "us"),
        brave_min_interval_seconds=_float("BRAVE_MIN_INTERVAL_SECONDS", 1.1),
        brave_max_retries=_int("BRAVE_MAX_RETRIES", 4),
        brave_timeout_seconds=_float("BRAVE_TIMEOUT_SECONDS", 20.0),
        job_search_queries=os.environ.get("JOB_SEARCH_QUERIES", ""),
        job_search_queries_path=_str("JOB_SEARCH_QUERIES_PATH"),
        search_queries_per_run=_int("SEARCH_QUERIES_PER_RUN", 0),
        search_interval_minutes=_int("SEARCH_INTERVAL_MINUTES", 30),
        max_new_jobs_per_run=_int("MAX_NEW_JOBS_PER_RUN", 50),
        max_new_jobs_per_day=_int("MAX_NEW_JOBS_PER_DAY", 300),
        max_queue_backlog=_int("MAX_QUEUE_BACKLOG", 200),
        title_blacklist=_csv("TITLE_BLACKLIST", DEFAULT_TITLE_BLACKLIST),
        blocked_domains=_csv("BLOCKED_DOMAINS", DEFAULT_BLOCKED_DOMAINS),
        rescrape_after_days=_int("RESCRAPE_AFTER_DAYS", 0),
        retry_failed_after_hours=_int("RETRY_FAILED_AFTER_HOURS", 6),
        max_scrape_attempts=_int("MAX_SCRAPE_ATTEMPTS", 3),
        stuck_queued_after_minutes=_int("STUCK_QUEUED_AFTER_MINUTES", 120),
        job_expire_after_days=_int("JOB_EXPIRE_AFTER_DAYS", 30),
        duplicate_detection_enabled=_bool("DUPLICATE_DETECTION_ENABLED", True),
        simhash_max_distance=_int("SIMHASH_MAX_DISTANCE", 3),
        duplicate_window_days=_int("DUPLICATE_WINDOW_DAYS", 30),
        storage_connection_string=storage_conn,
        storage_account_name=_str("STORAGE_ACCOUNT_NAME") or _str("AzureWebJobsStorage__accountName"),
        job_url_queue_name=_str("JOB_URL_QUEUE_NAME", "job-urls"),
        notification_queue_name=_str("NOTIFICATION_QUEUE_NAME", "job-notifications"),
        config_container=_str("CONFIG_CONTAINER", "config"),
        profile_blob_name=_str("PROFILE_BLOB_NAME", "candidate_profile.json"),
        profile_path=_str("PROFILE_PATH"),
        profile_cache_ttl_seconds=_int("PROFILE_CACHE_TTL_SECONDS", 300),
        firecrawl_api_key=_str("FIRECRAWL_API_KEY"),
        firecrawl_base_url=_str("FIRECRAWL_BASE_URL", "https://api.firecrawl.dev/v2"),
        firecrawl_timeout_seconds=_float("FIRECRAWL_TIMEOUT_SECONDS", 90.0),
        firecrawl_max_retries=_int("FIRECRAWL_MAX_RETRIES", 3),
        firecrawl_max_rps=_float("FIRECRAWL_MAX_RPS", 2.0),
        firecrawl_max_age_ms=_int("FIRECRAWL_MAX_AGE_MS", 86_400_000),
        min_scraped_content_chars=_int("MIN_SCRAPED_CONTENT_CHARS", 200),
        max_content_chars=_int("MAX_CONTENT_CHARS", 50_000),
        service_bus_connection_string=_str("SERVICE_BUS_CONNECTION_STRING"),
        service_bus_namespace=_str("SERVICE_BUS_CONNECTION_STRING__fullyQualifiedNamespace"),
        service_bus_queue_name=_str("SERVICE_BUS_QUEUE_NAME", "scraped-jobs"),
        service_bus_max_delivery_count=_int("SERVICE_BUS_MAX_DELIVERY_COUNT", 5),
        gemini_api_key=_str("GEMINI_API_KEY"),
        gemini_model=_str("GEMINI_MODEL", "gemini-3.6-flash"),
        gemini_base_url=_str("GEMINI_BASE_URL", "https://generativelanguage.googleapis.com/v1beta"),
        gemini_timeout_seconds=_float("GEMINI_TIMEOUT_SECONDS", 90.0),
        gemini_http_max_retries=_int("GEMINI_HTTP_MAX_RETRIES", 3),
        gemini_max_schema_attempts=_int("GEMINI_MAX_SCHEMA_ATTEMPTS", 3),
        gemini_max_rpm=_int("GEMINI_MAX_RPM", 30),
        gemini_temperature=_float("GEMINI_TEMPERATURE", 0.1),
        gemini_max_output_tokens=_int("GEMINI_MAX_OUTPUT_TOKENS", 8192),
        max_job_chars_for_llm=_int("MAX_JOB_CHARS_FOR_LLM", 30_000),
        prompt_path=_str("PROMPT_PATH"),
        decision_strong_min=_int("DECISION_STRONG_MIN", 85),
        decision_match_min=_int("DECISION_MATCH_MIN", 70),
        decision_maybe_min=_int("DECISION_MAYBE_MIN", 55),
        decision_weak_min=_int("DECISION_WEAK_MIN", 40),
        hard_blocker_score_cap=_int("HARD_BLOCKER_SCORE_CAP", 40),
        llm_score_weight=_float("LLM_SCORE_WEIGHT", 0.5),
        database_connection_string=_str("DATABASE_CONNECTION_STRING"),
        database_connect_timeout_seconds=_int("DATABASE_CONNECT_TIMEOUT_SECONDS", 15),
        notifications_enabled=_bool("NOTIFICATIONS_ENABLED", True),
        notification_provider=_str("NOTIFICATION_PROVIDER").lower(),
        notification_api_key=_str("NOTIFICATION_API_KEY"),
        notification_target=_str("NOTIFICATION_TARGET"),
        ntfy_server=_str("NTFY_SERVER", "https://ntfy.sh"),
        match_notification_threshold=_int("MATCH_NOTIFICATION_THRESHOLD", 85),
        notification_min_confidence=_float("NOTIFICATION_MIN_CONFIDENCE", 0.6),
        notification_max_attempts=_int("NOTIFICATION_MAX_ATTEMPTS", 5),
        notification_dedup_window_days=_int("NOTIFICATION_DEDUP_WINDOW_DAYS", 14),
    )

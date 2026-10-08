"""Job lifecycle states and the message contracts between pipeline stages.

All queue payloads are versioned pydantic models. ``extra='ignore'`` on read keeps
consumers forward-compatible with newer producers during rolling deployments.
"""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class JobStatus(str, Enum):
    """Pipeline state. The *outcome* (strong_match, reject...) lives in ``jobs.decision``."""

    NEW = "new"  # recorded, not yet confirmed on the ingest queue
    QUEUED = "queued"  # message is on the ingest queue
    SCRAPING = "scraping"  # a scraper holds the lease
    SCRAPED = "scraped"  # content saved, hand-off to Service Bus pending
    EVALUATION_QUEUED = "evaluation_queued"  # message is on Service Bus
    EVALUATING = "evaluating"  # an evaluator holds the lease
    EVALUATED = "evaluated"  # evaluation stored; see jobs.decision
    SCRAPE_FAILED = "scrape_failed"
    EVALUATION_FAILED = "evaluation_failed"
    CLOSED = "closed"  # posting is gone (404/410 or LLM says closed)
    EXPIRED = "expired"  # too old, retired by maintenance


class _Msg(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    def to_json(self) -> str:
        return self.model_dump_json()

    @classmethod
    def from_json(cls, raw: str | bytes) -> "_Msg":
        return cls.model_validate_json(raw)


class DiscoveredJobMessage(_Msg):
    """Storage Queue ``job-urls``: search -> scraper."""

    schema_version: int = 1
    job_id: str
    url: str
    normalized_url: str
    source: str = "brave"
    source_domain: str = ""
    search_query: str
    search_location: str | None = None
    search_run_id: str | None = None
    title_hint: str | None = None
    snippet: str | None = None
    rank: int | None = None
    discovered_at: datetime = Field(default_factory=utcnow)
    # Why this message exists: new | requeue_stale | rescrape
    reason: str = "new"


class ScrapedJobMessage(_Msg):
    """Service Bus queue: scraper -> evaluator."""

    schema_version: int = 1
    job_id: str
    url: str
    normalized_url: str
    title: str = ""
    source: str = ""  # domain the page was served from
    search_query: str = ""
    discovered_at: datetime | None = None
    scraped_at: datetime = Field(default_factory=utcnow)
    content: str
    content_truncated: bool = False  # True => full text is in the database
    content_hash: str
    content_length: int = 0
    scrape_duration_ms: float | None = None
    scrape_attempt: int = 1
    reevaluate: bool = False  # force a new evaluation even if one exists
    metadata: dict[str, Any] = Field(default_factory=dict)


class NotificationMessage(_Msg):
    """Storage Queue ``job-notifications``: evaluator/sweeper -> notifier."""

    schema_version: int = 1
    job_id: str
    notification_id: int
    evaluation_id: int


class SearchHit(BaseModel):
    """One parsed Brave result."""

    url: str
    title: str = ""
    description: str = ""
    age: str | None = None
    page_age: str | None = None
    domain: str = ""
    rank: int = 0

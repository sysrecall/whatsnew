"""Wire formats for the three queues. Versioned so they can evolve safely."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = 1


class _Message(BaseModel):
    # Ignore unknown fields so a newer producer never breaks an older consumer.
    model_config = ConfigDict(extra="ignore")

    schema_version: int = SCHEMA_VERSION

    def to_json(self) -> str:
        return self.model_dump_json()

    @classmethod
    def from_json(cls, raw: str | bytes):
        return cls.model_validate_json(raw)


class JobDiscoveredMessage(_Message):
    """Search -> Queue Storage (``job-urls``)."""

    job_id: str  # deterministic UUID5 of the normalized URL; the correlation id
    url: str
    normalized_url: str
    search_query: str
    source: str = "brave"
    discovered_at: datetime
    run_id: str | None = None
    title_hint: str | None = None
    snippet: str | None = None
    rank: int | None = None  # position within the search results
    page_age: str | None = None  # Brave's "age" hint, e.g. "3 hours ago"


class ScrapedJobMessage(_Message):
    """Scraper -> Service Bus (``scraped-jobs``)."""

    job_id: str
    url: str
    normalized_url: str
    title: str | None = None
    source: str  # domain, e.g. "boards.greenhouse.io"
    search_query: str | None = None
    discovered_at: datetime | None = None
    scraped_at: datetime
    content: str
    content_hash: str
    content_truncated: bool = False
    run_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class NotificationMessage(_Message):
    """Evaluator -> Queue Storage (``job-notifications``)."""

    job_id: str
    evaluation_id: str
    channel: str
    score: int
    requested_at: datetime

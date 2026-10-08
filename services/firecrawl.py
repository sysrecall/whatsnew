"""Firecrawl scrape client (replaces the Playwright server)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx

from core.config import Settings
from core.errors import InvalidUrlError, PageGoneError, PermanentError, RateLimitedError, TransientError
from core.logging import StageLogger
from core.retry import retry_call

log = StageLogger("scrape", name="pipeline.firecrawl")


@dataclass
class ScrapeResult:
    url: str
    final_url: str
    title: str
    markdown: str
    status_code: int | None
    metadata: dict[str, Any] = field(default_factory=dict)
    attempts: int = 1


def _first(value: Any) -> str:
    """Firecrawl metadata fields are sometimes a string, sometimes a list of strings."""
    if isinstance(value, list):
        value = value[0] if value else ""
    return value if isinstance(value, str) else ""


def parse_scrape_response(url: str, payload: Any, *, min_chars: int = 0) -> ScrapeResult:
    """Turn a Firecrawl JSON body into a ``ScrapeResult`` or raise a classified error.

    * target page returned 404/410            -> ``PageGoneError`` (posting closed)
    * target page returned 401/403/429/5xx    -> ``TransientError`` for 429/5xx, else Permanent
    * content shorter than ``min_chars``      -> ``TransientError`` (JS-heavy pages are often
      empty on the first try; retried, then recorded as ``scrape_failed``)
    """
    if not isinstance(payload, dict):
        raise TransientError("firecrawl returned a non-object response")
    if payload.get("success") is False:
        raise TransientError(f"firecrawl reported failure: {str(payload.get('error'))[:200]}")

    data = payload.get("data")
    if not isinstance(data, dict):
        raise TransientError("firecrawl response missing 'data'")

    meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
    status = meta.get("statusCode")
    status = status if isinstance(status, int) else None
    if status in (404, 410):
        raise PageGoneError(f"target page returned {status}")
    if status is not None and (status == 429 or status >= 500):
        raise TransientError(f"target page returned {status}")
    if status in (401, 403):
        raise PermanentError(f"target page blocked access ({status})")

    markdown = data.get("markdown")
    markdown = markdown.strip() if isinstance(markdown, str) else ""
    if len(markdown) < min_chars:
        raise TransientError(f"scraped content too short ({len(markdown)} chars)")

    return ScrapeResult(
        url=url,
        final_url=_first(meta.get("url")) or _first(meta.get("sourceURL")) or url,
        title=_first(meta.get("title")),
        markdown=markdown,
        status_code=status,
        metadata={
            k: meta[k]
            for k in ("title", "description", "language", "url", "sourceURL", "statusCode", "contentType")
            if k in meta
        },
    )


class FirecrawlClient:
    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        budget: Any | None = None,
    ):
        settings.require("firecrawl_api_key")
        self._budget = budget  # services.budget.BudgetGuard (or None for unlimited)
        self._s = settings
        # HTTP timeout must exceed Firecrawl's own scrape timeout.
        http_timeout = settings.firecrawl_timeout_ms / 1000 + 30
        self._client = client or httpx.Client(timeout=httpx.Timeout(http_timeout, connect=10.0))
        self._sleep = sleep
        self._clock = clock
        self._last_call = 0.0

    def close(self) -> None:
        self._client.close()

    def _pace(self) -> None:
        gap = self._s.firecrawl_min_interval_seconds
        if gap <= 0:
            return
        wait = self._last_call + gap - self._clock()
        if wait > 0:
            self._sleep(wait)
        self._last_call = self._clock()

    def _scrape_once(self, url: str, request_id: str | None) -> ScrapeResult:
        if self._budget is not None:
            self._budget.reserve()  # raises BudgetExceededError BEFORE any request/spend
        self._pace()
        body: dict[str, Any] = {
            "url": url,
            "formats": ["markdown"],
            "onlyMainContent": True,
            "timeout": self._s.firecrawl_timeout_ms,
            "maxAge": self._s.firecrawl_max_age_ms,
        }
        headers = {
            "Authorization": f"Bearer {self._s.firecrawl_api_key}",
            "Content-Type": "application/json",
        }
        if request_id:
            headers["x-request-id"] = request_id[:128]
        try:
            res = self._client.post(self._s.firecrawl_base_url, json=body, headers=headers)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TransientError(f"firecrawl transport error: {exc!r}") from exc

        sc = res.status_code
        if sc == 429:
            raise RateLimitedError("firecrawl rate limited (429)", retry_after=_retry_after(res))
        if sc == 402:
            # Out of credits: retrying every message would just burn the queue. Surface loudly.
            raise PermanentError("firecrawl: insufficient credits (402)")
        if sc == 409:
            raise TransientError("firecrawl: duplicate in-flight request (409)")
        if sc in (400, 401, 403):
            raise PermanentError(f"firecrawl rejected request ({sc}): {res.text[:200]}")
        if sc == 404:
            # "404" from the API itself, not the target page (that arrives as metadata.statusCode).
            raise PermanentError(f"firecrawl endpoint/resource not found (404): {res.text[:200]}")
        if sc >= 500:
            raise TransientError(f"firecrawl server error {sc}")
        if sc >= 400:
            raise PermanentError(f"firecrawl client error {sc}: {res.text[:200]}")
        try:
            payload = res.json()
        except ValueError as exc:
            raise TransientError("firecrawl returned non-JSON body") from exc
        return parse_scrape_response(url, payload, min_chars=self._s.min_scraped_chars)

    def scrape(self, url: str, *, job_id: str | None = None) -> ScrapeResult:
        """Scrape with bounded retries. Raises Permanent/PageGone/Transient after exhaustion."""
        attempts_made = 0

        def attempt() -> ScrapeResult:
            nonlocal attempts_made
            attempts_made += 1
            # No x-request-id: it replays *completed* responses, which would hide retries after
            # a too-short result. The DB lease already gives us idempotency.
            return self._scrape_once(url, None)

        result = retry_call(
            attempt,
            attempts=self._s.firecrawl_max_attempts,
            base_delay=2.0,
            max_delay=30.0,
            on_retry=lambda n, exc, delay: (log.bind(job_id) if job_id else log).warning(
                "firecrawl.retry", attempt=n, delay_s=round(delay, 1), error=str(exc)
            ),
            sleep=self._sleep,
        )
        result.attempts = attempts_made
        return result


def _retry_after(res: httpx.Response) -> float | None:
    raw = res.headers.get("retry-after")
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            return None
    return None

"""Brave Search API client (replaces SerpApi)."""

from __future__ import annotations

import time
from typing import Any, Callable

import httpx

from core.config import Settings
from core.errors import PermanentError, RateLimitedError, TransientError
from core.logging import StageLogger
from core.retry import retry_call
from models.job import SearchHit
from models.search_config import SearchQuery
from services.deduplication import url_domain

log = StageLogger("search", name="pipeline.brave")

BRAVE_MAX_COUNT = 20  # API limit per request
BRAVE_MAX_OFFSET = 9  # API limit on page index


def parse_results(payload: dict[str, Any], *, rank_offset: int = 0) -> list[SearchHit]:
    """Parse ``web.results`` defensively - a malformed entry is skipped, never fatal."""
    web = payload.get("web") if isinstance(payload, dict) else None
    results = web.get("results") if isinstance(web, dict) else None
    if not isinstance(results, list):
        return []
    hits: list[SearchHit] = []
    for i, item in enumerate(results):
        if not isinstance(item, dict):
            continue
        url = item.get("url")
        if not isinstance(url, str) or not url:
            continue
        title = item.get("title") if isinstance(item.get("title"), str) else ""
        desc = item.get("description") if isinstance(item.get("description"), str) else ""
        hits.append(
            SearchHit(
                url=url,
                title=title,
                description=desc,
                age=item.get("age") if isinstance(item.get("age"), str) else None,
                page_age=item.get("page_age") if isinstance(item.get("page_age"), str) else None,
                domain=url_domain(url),
                rank=rank_offset + i,
            )
        )
    return hits


class BraveSearchClient:
    def __init__(
        self,
        settings: Settings,
        *,
        client: httpx.Client | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        budget: Any | None = None,
    ):
        settings.require("brave_api_key")
        self._budget = budget
        self._s = settings
        self._client = client or httpx.Client(timeout=httpx.Timeout(20.0, connect=10.0))
        self._sleep = sleep
        self._clock = clock
        self._last_call = 0.0

    def close(self) -> None:
        self._client.close()

    # -- pacing -------------------------------------------------------
    def _pace(self) -> None:
        gap = self._s.brave_min_interval_seconds
        if gap <= 0:
            return
        wait = self._last_call + gap - self._clock()
        if wait > 0:
            self._sleep(wait)
        self._last_call = self._clock()

    # -- one HTTP call -------------------------------------------------
    def _request(self, params: dict[str, Any]) -> dict[str, Any]:
        if self._budget is not None:
            self._budget.reserve()
        self._pace()
        try:
            res = self._client.get(
                self._s.brave_base_url,
                params=params,
                headers={
                    "Accept": "application/json",
                    "X-Subscription-Token": self._s.brave_api_key,
                },
            )
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            raise TransientError(f"brave transport error: {exc!r}") from exc

        if res.status_code == 429:
            retry_after = _retry_after(res)
            raise RateLimitedError("brave rate limited (429)", retry_after=retry_after)
        if res.status_code >= 500:
            raise TransientError(f"brave server error {res.status_code}")
        if res.status_code in (401, 403, 422):
            raise PermanentError(f"brave rejected request ({res.status_code}): {res.text[:200]}")
        if res.status_code >= 400:
            raise PermanentError(f"brave client error {res.status_code}: {res.text[:200]}")
        try:
            return res.json()
        except ValueError as exc:
            raise TransientError("brave returned non-JSON body") from exc

    # -- public ---------------------------------------------------------
    def search(self, q: SearchQuery) -> list[SearchHit]:
        """Run one configured query, paging until ``max_results`` is reached."""
        wanted = q.max_results or self._s.brave_results_per_query
        per_page = min(BRAVE_MAX_COUNT, wanted)
        pages = min(self._s.brave_max_pages, BRAVE_MAX_OFFSET + 1)
        freshness = q.freshness if q.freshness is not None else self._s.brave_freshness
        country = q.country or self._s.brave_country

        hits: list[SearchHit] = []
        for page in range(pages):
            if len(hits) >= wanted:
                break
            params: dict[str, Any] = {
                "q": q.effective_text,
                "count": per_page,
                "offset": page,
                "country": country,
                "safesearch": "moderate",
            }
            if freshness:
                params["freshness"] = freshness

            payload = retry_call(
                lambda p=params: self._request(p),
                attempts=self._s.brave_max_attempts,
                base_delay=2.0,
                max_delay=30.0,
                on_retry=lambda n, exc, delay: log.warning(
                    "brave.retry", query=q.query, attempt=n, delay_s=round(delay, 1), error=str(exc)
                ),
                sleep=self._sleep,
            )
            page_hits = parse_results(payload, rank_offset=page * per_page)
            hits.extend(page_hits)
            if len(page_hits) < per_page:
                break  # last page
        return hits[:wanted]


def _retry_after(res: httpx.Response) -> float | None:
    """Prefer Retry-After, else Brave's X-RateLimit-Reset (seconds until window resets)."""
    for header in ("retry-after", "x-ratelimit-reset"):
        raw = res.headers.get(header)
        if raw:
            try:
                # X-RateLimit-Reset may be comma-separated "per-second, per-month"; take the first.
                return max(0.0, float(raw.split(",")[0].strip()))
            except ValueError:
                continue
    return None

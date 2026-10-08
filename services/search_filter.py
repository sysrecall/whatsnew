"""Search-result filtering.

Ported from the Go ``filter.go``: drop listings whose *title* contains a blacklisted
seniority keyword. Two deliberate improvements over the original:

* keywords match on word boundaries ("lead" no longer rejects "Leading Edge Labs" or
  "Misleading"), and "sr." / "sr" are both handled;
* the list is configuration (``TITLE_EXCLUDE_KEYWORDS`` / per-query override), not code.
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Iterable

from models.job import SearchHit
from services.deduplication import url_domain


@lru_cache(maxsize=64)
def _compile(keywords: tuple[str, ...]) -> re.Pattern[str] | None:
    parts: list[str] = []
    for kw in keywords:
        kw = kw.strip().lower()
        if not kw:
            continue
        stem = re.escape(kw.rstrip("."))
        if kw.endswith("."):
            parts.append(rf"(?<![a-z0-9]){stem}\.?(?![a-z0-9])")
        else:
            parts.append(rf"(?<![a-z0-9]){stem}(?![a-z0-9])")
    return re.compile("|".join(parts), re.I) if parts else None


def title_is_excluded(title: str, keywords: Iterable[str]) -> bool:
    pattern = _compile(tuple(keywords))
    return bool(pattern and pattern.search(title or ""))


def _domain_matches(domain: str, patterns: Iterable[str]) -> bool:
    return any(domain == p or domain.endswith("." + p) for p in (x.lower().lstrip(".") for x in patterns))


def filter_hits(
    hits: Iterable[SearchHit],
    *,
    exclude_title_keywords: Iterable[str],
    blocked_domains: Iterable[str] = (),
    allowed_domains: Iterable[str] = (),
) -> tuple[list[SearchHit], dict[str, int]]:
    """Return (kept, drop_reasons) so the scheduler can log *why* results were dropped."""
    kept: list[SearchHit] = []
    dropped = {"title_keyword": 0, "blocked_domain": 0, "not_allowed_domain": 0}
    blocked, allowed = tuple(blocked_domains), tuple(allowed_domains)
    keywords = tuple(exclude_title_keywords)
    for hit in hits:
        domain = hit.domain or url_domain(hit.url)
        if blocked and _domain_matches(domain, blocked):
            dropped["blocked_domain"] += 1
        elif allowed and not _domain_matches(domain, allowed):
            dropped["not_allowed_domain"] += 1
        elif title_is_excluded(hit.title, keywords):
            dropped["title_keyword"] += 1
        else:
            kept.append(hit)
    return kept, dropped

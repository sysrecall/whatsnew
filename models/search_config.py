"""Search configuration: what to ask Brave, loaded at runtime (never hard-coded)."""

from __future__ import annotations

import json
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from core.errors import ConfigError


class SearchQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(min_length=2, max_length=400)
    location: str | None = None  # appended to the query text when present
    freshness: str | None = None  # override Brave freshness (pd|pw|pm|py)
    max_results: int | None = Field(default=None, ge=1, le=100)
    country: str | None = None
    exclude_title_keywords: list[str] | None = None  # override global filter
    enabled: bool = True

    @field_validator("freshness")
    @classmethod
    def _freshness(cls, v: str | None) -> str | None:
        if v is None or v == "" or v in {"pd", "pw", "pm", "py"} or ".." in v:
            return v or None
        raise ValueError("freshness must be pd, pw, pm, py or a 'YYYY-MM-DDtoYYYY-MM-DD' range")

    @property
    def effective_text(self) -> str:
        """The text actually sent to Brave."""
        if self.location and self.location.lower() not in self.query.lower():
            return f"{self.query} {self.location}"
        return self.query


def parse_search_queries(raw: str | list[Any] | dict[str, Any]) -> list[SearchQuery]:
    """Accepts a JSON string, a list of objects/strings, or ``{"queries": [...]}``."""
    data: Any = raw
    if isinstance(raw, str):
        try:
            data = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"search queries are not valid JSON: {exc}") from exc
    if isinstance(data, dict):
        data = data.get("queries", [])
    if not isinstance(data, list):
        raise ConfigError("search queries must be a JSON list")

    out: list[SearchQuery] = []
    seen: set[str] = set()
    for item in data:
        if isinstance(item, str):
            item = {"query": item}
        try:
            q = SearchQuery.model_validate(item)
        except Exception as exc:  # pydantic.ValidationError -> config error with context
            raise ConfigError(f"invalid search query entry {item!r}: {exc}") from exc
        if not q.enabled:
            continue
        key = q.effective_text.lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(q)
    return out

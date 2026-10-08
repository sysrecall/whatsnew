import json
from datetime import datetime, timezone

import pytest
from pydantic import ValidationError

from models.job import DiscoveredJobMessage, NotificationMessage, ScrapedJobMessage
from models.search_config import parse_search_queries
from core.errors import ConfigError


def test_discovered_roundtrip_and_defaults():
    m = DiscoveredJobMessage(job_id="a" * 32, url="https://x.com/1", normalized_url="https://x.com/1",
                             search_query="q", discovered_at=datetime(2026, 10, 7, tzinfo=timezone.utc))
    back = DiscoveredJobMessage.from_json(m.to_json())
    assert back == m and back.source == "brave" and back.schema_version == 1
    assert json.loads(m.to_json())["discovered_at"].startswith("2026-10-07")


def test_consumers_ignore_unknown_fields_but_require_core_ones():
    raw = json.dumps({"job_id": "j", "url": "u", "normalized_url": "n", "search_query": "q", "future_field": 1})
    assert DiscoveredJobMessage.from_json(raw).job_id == "j"
    with pytest.raises(ValidationError):
        DiscoveredJobMessage.from_json(json.dumps({"url": "u"}))
    with pytest.raises(ValidationError):
        DiscoveredJobMessage.from_json("not json")


def test_scraped_and_notification_roundtrip():
    s = ScrapedJobMessage(job_id="j", url="u", normalized_url="n", content="hello", content_hash="h")
    assert ScrapedJobMessage.from_json(s.to_json()).content == "hello"
    n = NotificationMessage(job_id="j", notification_id=3, evaluation_id=4)
    assert NotificationMessage.from_json(n.to_json()).notification_id == 3


def test_search_query_config_formats_and_dedup():
    qs = parse_search_queries('[{"query":"python backend","location":"remote"},"python backend remote",'
                              '{"query":"off","enabled":false}]')
    assert len(qs) == 1 and qs[0].effective_text == "python backend remote"
    assert len(parse_search_queries({"queries": ["a b"]})) == 1
    with pytest.raises(ConfigError):
        parse_search_queries("{bad")
    with pytest.raises(ConfigError):
        parse_search_queries([{"query": "x y", "freshness": "bogus"}])

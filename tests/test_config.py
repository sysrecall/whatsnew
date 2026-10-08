import json

import pytest

from core.config import Settings
from core.errors import ConfigError
from services.config_store import ConfigStore
from tests.conftest import make_settings


def test_defaults_and_env_overrides():
    s = Settings.from_env({})
    assert s.match_notification_threshold == 85 and s.title_exclude_keywords[:2] == ("senior", "staff")
    s = Settings.from_env({"MATCH_NOTIFICATION_THRESHOLD": "90", "AZURE_SERVICE_BUS_CONNECTION_STRING": "x",
                           "TITLE_EXCLUDE_KEYWORDS": ""})
    assert s.match_notification_threshold == 90 and s.service_bus_connection_string == "x" and s.title_exclude_keywords == ()


def test_invalid_config_fails_loudly():
    with pytest.raises(ConfigError):
        Settings.from_env({"BRAVE_MAX_PAGES": "abc"})
    with pytest.raises(ConfigError):
        Settings.from_env({"THRESHOLD_STRONG_MATCH": "50", "THRESHOLD_MATCH": "70"})
    with pytest.raises(ConfigError, match="gemini_api_key"):
        Settings.from_env({}).require("gemini_api_key")


def test_profile_and_queries_from_blob_with_cache_and_last_good_fallback():
    now = [0.0]
    blobs = {"profile.json": json.dumps({"skills": ["Go"]}), "search_queries.json": '["go developer"]'}
    reads = []

    def reader(container, blob):
        reads.append(blob)
        return blobs.get(blob)

    store = ConfigStore(make_settings(CONFIG_CACHE_TTL_SECONDS=60), blob_reader=reader, clock=lambda: now[0])
    assert store.profile().skills == ["Go"] and store.search_queries()[0].query == "go developer"
    store.profile(); store.profile()
    assert reads.count("profile.json") == 1  # cached

    blobs["profile.json"] = json.dumps({"skills": ["Rust"]})
    now[0] = 61
    assert store.profile().skills == ["Rust"]  # edited without redeploy

    blobs["profile.json"] = "{ broken json"
    now[0] = 200
    assert store.profile().skills == ["Rust"]  # bad edit -> keeps last good value


def test_queries_env_overrides_blob_and_empty_is_error():
    store = ConfigStore(make_settings(JOB_SEARCH_QUERIES='[{"query":"a b"}]'), blob_reader=lambda c, b: None)
    assert store.search_queries()[0].query == "a b"
    with pytest.raises(ConfigError):
        ConfigStore(make_settings(), blob_reader=lambda c, b: "[]").search_queries()
    with pytest.raises(ConfigError):
        ConfigStore(make_settings(), blob_reader=lambda c, b: None).profile()

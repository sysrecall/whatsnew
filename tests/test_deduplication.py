import pytest

from core.errors import InvalidUrlError
from services.deduplication import (
    RunDeduper, clean_url, content_hash, dedupe_key, make_job_id, normalize_url, validate_job_url,
)


@pytest.mark.parametrize("a,b", [
    ("https://example.com/jobs/123", "https://example.com/jobs/123/"),
    ("https://example.com/jobs/123?utm_source=x&utm_medium=y", "https://example.com/jobs/123"),
    ("https://example.com/jobs/123#apply", "https://example.com/jobs/123"),
    ("http://WWW.Example.com/jobs/123", "https://example.com/jobs/123"),
    ("https://example.com/jobs/123?b=2&a=1", "https://example.com/jobs/123?a=1&b=2"),
    ("https://example.com//jobs///123", "https://example.com/jobs/123"),
    ("https://example.com/jobs/123?gclid=abc&fbclid=zzz&ref=linkedin", "https://example.com/jobs/123"),
    ("https://example.com:443/jobs/123", "https://example.com/jobs/123"),
])
def test_same_job_normalizes_identically(a, b):
    assert normalize_url(a) == normalize_url(b)
    assert make_job_id(normalize_url(a)) == make_job_id(normalize_url(b))


def test_identifying_params_are_preserved():
    assert normalize_url("https://boards.greenhouse.io/acme/jobs/1?gh_jid=42&gh_src=tw") == \
        "https://boards.greenhouse.io/acme/jobs/1?gh_jid=42"
    assert normalize_url("https://x.com/job?id=1") != normalize_url("https://x.com/job?id=2")


def test_clean_url_keeps_www_but_strips_tracking():
    assert clean_url("https://www.example.com/j/1/?utm_source=a#x") == "https://www.example.com/j/1"


@pytest.mark.parametrize("bad", [
    "", "ftp://example.com/x", "javascript:alert(1)", "https://localhost/x", "http://127.0.0.1/x",
    "http://169.254.169.254/latest/meta-data", "http://10.0.0.5/x", "https://user:pw@example.com/x",
    "https://example.com:8080/x", "https://intranet/x", "https://foo.internal/x", "https://exa mple.com",
    "https://example.com/" + "a" * 3000,
])
def test_invalid_urls_rejected(bad):
    with pytest.raises(InvalidUrlError):
        validate_job_url(bad)


def test_job_id_is_deterministic_and_32_hex():
    jid = make_job_id("https://example.com/a")
    assert jid == make_job_id("https://example.com/a") and len(jid) == 32 and int(jid, 16) >= 0


def test_content_hash_ignores_whitespace_and_case():
    assert content_hash("Hello   World\n") == content_hash("hello world")
    assert content_hash("a") != content_hash("b")


def test_dedupe_key_same_company_and_title():
    k1 = dedupe_key("Example Corp, Inc.", "Backend Engineer (Remote)")
    k2 = dedupe_key("example corp", "backend engineer")
    assert k1 == k2 and k1 is not None
    assert dedupe_key("Other Co", "Backend Engineer") != k1
    assert dedupe_key(None, "x") is None


def test_run_deduper():
    d = RunDeduper()
    assert d.add("a") and not d.add("a") and d.add("b") and len(d) == 2

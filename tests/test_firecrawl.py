import httpx
import pytest

from core.errors import PageGoneError, PermanentError, RateLimitedError, TransientError
from services.firecrawl import FirecrawlClient, parse_scrape_response
from tests.conftest import make_settings

TEXT = "# Backend Engineer\n" + "Responsibilities and requirements. " * 10


def ok(status=200, markdown=TEXT, title="Backend Engineer"):
    return {"success": True, "data": {"markdown": markdown, "metadata": {
        "title": title, "statusCode": status, "sourceURL": "https://a.com/1", "url": "https://a.com/1"}}}


def test_parse_success():
    r = parse_scrape_response("https://a.com/1", ok(), min_chars=50)
    assert r.title == "Backend Engineer" and r.markdown.startswith("# Backend") and r.status_code == 200


def test_parse_title_list_and_missing_fields():
    p = ok()
    p["data"]["metadata"]["title"] = ["First", "Second"]
    assert parse_scrape_response("u", p).title == "First"


@pytest.mark.parametrize("payload,exc", [
    (ok(status=404), PageGoneError), (ok(status=410), PageGoneError),
    (ok(status=403), PermanentError), (ok(status=503), TransientError),
    (ok(markdown="tiny"), TransientError), ({"success": False, "error": "x"}, TransientError),
    ({"success": True}, TransientError), ("nope", TransientError),
])
def test_parse_classifies_failures(payload, exc):
    with pytest.raises(exc):
        parse_scrape_response("u", payload, min_chars=50)


def make(handler, **kw):
    return FirecrawlClient(make_settings(**kw), client=httpx.Client(transport=httpx.MockTransport(handler)),
                           sleep=lambda x: None)


def test_scrape_request_shape_and_retry_on_short_content():
    bodies, n = [], [0]

    def handler(req: httpx.Request):
        n[0] += 1
        bodies.append(req.read())
        assert req.headers["authorization"] == "Bearer fc-test"
        return httpx.Response(200, json=ok(markdown="x" if n[0] == 1 else TEXT))

    res = make(handler).scrape("https://a.com/1", job_id="j")
    assert res.attempts == 2 and b'"formats":["markdown"]' in bodies[0].replace(b" ", b"")


def test_http_error_mapping():
    with pytest.raises(PermanentError, match="credits"):
        make(lambda r: httpx.Response(402)).scrape("https://a.com/1")
    with pytest.raises(RateLimitedError):
        make(lambda r: httpx.Response(429), FIRECRAWL_MAX_ATTEMPTS=1).scrape("https://a.com/1")
    with pytest.raises(TransientError):
        make(lambda r: httpx.Response(502), FIRECRAWL_MAX_ATTEMPTS=2).scrape("https://a.com/1")
    with pytest.raises(PageGoneError):
        make(lambda r: httpx.Response(200, json=ok(status=404))).scrape("https://a.com/1")

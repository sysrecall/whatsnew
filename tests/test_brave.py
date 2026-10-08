import httpx
import pytest

from core.errors import PermanentError, TransientError
from models.search_config import SearchQuery
from services.brave_search import BraveSearchClient, parse_results
from tests.conftest import make_settings

PAYLOAD = {"web": {"results": [
    {"title": "Backend Engineer", "url": "https://www.acme.com/jobs/1", "description": "d", "age": "2 hours ago"},
    {"title": "no url"}, "garbage", {"url": "https://b.com/2", "title": None},
]}}


def test_parse_results_is_defensive():
    hits = parse_results(PAYLOAD)
    assert [h.url for h in hits] == ["https://www.acme.com/jobs/1", "https://b.com/2"]
    assert hits[0].domain == "acme.com" and hits[0].age == "2 hours ago" and hits[1].title == ""
    assert parse_results({}) == [] and parse_results({"web": {"results": "x"}}) == []


def client(handler, **settings):
    s = make_settings(**settings)
    return BraveSearchClient(s, client=httpx.Client(transport=httpx.MockTransport(handler)), sleep=lambda x: None)


def test_search_sends_auth_and_params():
    seen = {}

    def handler(req: httpx.Request):
        seen.update(headers=req.headers, params=dict(req.url.params))
        return httpx.Response(200, json=PAYLOAD)

    hits = client(handler).search(SearchQuery(query="python dev", location="remote", max_results=5))
    assert seen["headers"]["x-subscription-token"] == "brave-test"
    assert seen["params"]["q"] == "python dev remote" and seen["params"]["freshness"] == "pd"
    assert seen["params"]["count"] == "5" and len(hits) == 2


def test_retries_429_and_5xx_then_succeeds():
    calls = []

    def handler(req):
        calls.append(1)
        return httpx.Response([429, 503, 200][len(calls) - 1], json=PAYLOAD, headers={"retry-after": "1"})

    assert len(client(handler).search(SearchQuery(query="python dev"))) == 2
    assert len(calls) == 3


def test_gives_up_after_max_attempts():
    with pytest.raises(TransientError):
        client(lambda r: httpx.Response(503), BRAVE_MAX_ATTEMPTS=2).search(SearchQuery(query="python dev"))


def test_auth_failure_is_permanent_and_not_retried():
    calls = []

    def handler(r):
        calls.append(1)
        return httpx.Response(401, text="bad key")

    with pytest.raises(PermanentError):
        client(handler).search(SearchQuery(query="python dev"))
    assert len(calls) == 1


def test_paging_respects_max_results_and_pages():
    pages = []

    def handler(req):
        pages.append(req.url.params["offset"])
        items = [{"title": f"t{len(pages)}{i}", "url": f"https://x.com/{len(pages)}/{i}"} for i in range(3)]
        return httpx.Response(200, json={"web": {"results": items}})

    hits = client(handler, BRAVE_MAX_PAGES=3).search(SearchQuery(query="python dev", max_results=3))
    assert len(hits) == 3 and pages == ["0"]  # per_page == wanted, full page -> loop stops at wanted

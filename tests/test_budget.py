"""Call budgets: atomic reservation (real Postgres), client denial, and pipeline deferral."""

import threading

import httpx
import pytest

from core.errors import BudgetExceededError
from models.search_config import SearchQuery
from services import pipeline
from services.budget import BudgetGuard
from services.firecrawl import FirecrawlClient
from tests.conftest import make_settings
from tests.fakes import FakeBrave, FakeConfig, FakeFirecrawl, FakeQueue

URL = "https://boards.example.com/acme/jobs/1"


@pytest.fixture
def s(pg_dsn):
    return make_settings(DATABASE_CONNECTION_STRING=pg_dsn)


def test_reserve_is_all_or_nothing_across_periods(db):
    lim = {"day": 5, "week": 100, "month": 2}
    assert db.reserve_budget("firecrawl", 2, lim)[0]
    ok, blocking, used = db.reserve_budget("firecrawl", 1, lim)
    assert not ok and blocking == "month" and used["month"] == 2
    # the denied call must not have bumped the day/week counters
    assert db.budget_remaining("firecrawl", {"day": 5}) == 3
    assert db.budget_remaining("firecrawl", {}) is None


def test_providers_are_independent(db):
    assert db.reserve_budget("firecrawl", 1, {"day": 1})[0]
    assert db.reserve_budget("brave", 1, {"day": 1})[0]
    assert not db.reserve_budget("brave", 1, {"day": 1})[0]


def test_concurrent_workers_never_overshoot(db):
    lim, results = {"day": 5, "week": 7}, []

    def work():
        results.append(db.reserve_budget("firecrawl", 1, lim)[0])

    ts = [threading.Thread(target=work) for _ in range(10)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert results.count(True) == 5
    assert db.budget_remaining("firecrawl", lim) == 0


def test_period_rollover_uses_new_row(db):
    lim = {"day": 1}
    assert db.reserve_budget("firecrawl", 1, lim)[0]
    with db._tx() as cur:  # pretend that usage happened yesterday
        cur.execute("UPDATE api_usage SET period_start = period_start - 1")
    assert db.reserve_budget("firecrawl", 1, lim)[0]


def test_guard_unlimited_and_exceeded(db):
    assert BudgetGuard(db, "firecrawl", {"day": 0}).remaining() is None
    g = BudgetGuard(db, "firecrawl", {"day": 1})
    g.reserve()
    with pytest.raises(BudgetExceededError) as e:
        g.reserve()
    assert e.value.period == "day" and g.exhausted()


def test_firecrawl_denied_makes_no_http_call(db, pg_dsn):
    s = make_settings(DATABASE_CONNECTION_STRING=pg_dsn, FIRECRAWL_LIMIT_PER_DAY=0)
    hits = []

    def handler(req):
        hits.append(req)
        return httpx.Response(200, json={"success": True, "data": {"markdown": "x" * 100, "metadata": {}}})

    g = BudgetGuard(db, "firecrawl", {"day": 1})
    fc = FirecrawlClient(s, client=httpx.Client(transport=httpx.MockTransport(handler)), budget=g)
    fc.scrape(URL)
    n = len(hits)
    with pytest.raises(BudgetExceededError):
        fc.scrape(URL)
    assert len(hits) == n


def _discover(s, db, profile):
    brave = FakeBrave({"python dev": [(URL, "Backend Engineer")]})
    ingest = FakeQueue()
    pipeline.run_search(settings=s, db=db, config=FakeConfig([SearchQuery(query="python dev")], profile),
                        brave=brave, ingest=ingest, run_id="r")
    return ingest.sent[0]


def test_scrape_deferred_when_budget_spent_consumes_no_attempt(s, db, profile):
    msg = _discover(s, db, profile)
    g = BudgetGuard(db, "firecrawl", {"day": 1})
    g.reserve()  # budget now exhausted
    fc = FakeFirecrawl()
    out = pipeline.run_scrape(settings=s, db=db, firecrawl=fc, publisher=FakeQueue(),
                              raw_message=msg.to_json(), firecrawl_budget=g)
    assert out == "deferred_budget" and fc.calls == 0
    with db._tx() as cur:
        cur.execute("SELECT status, scrape_attempts FROM jobs")
        row = cur.fetchone()
    assert row["scrape_attempts"] == 0 and row["status"] != "failed"


def test_scrape_budget_denied_mid_flight_releases_job(s, db, profile):
    msg = _discover(s, db, profile)
    g = BudgetGuard(db, "firecrawl", {"day": 5})
    fc = FakeFirecrawl(error=BudgetExceededError("firecrawl", "day", 5, 5))
    out = pipeline.run_scrape(settings=s, db=db, firecrawl=fc, publisher=FakeQueue(),
                              raw_message=msg.to_json(), firecrawl_budget=g)
    assert out == "deferred_budget"
    with db._tx() as cur:
        cur.execute("SELECT status, scrape_attempts FROM jobs")
        row = cur.fetchone()
    assert row["status"] == "queued" and row["scrape_attempts"] == 0


def test_search_skips_when_firecrawl_budget_spent_and_caps_to_room(s, db, profile):
    g = BudgetGuard(db, "firecrawl", {"day": 1})
    brave = FakeBrave({"python dev": [(URL, "Backend Engineer"), (URL + "2", "Backend Engineer")]})
    ingest = FakeQueue()
    cfg = FakeConfig([SearchQuery(query="python dev")], profile)
    stats = pipeline.run_search(settings=s, db=db, config=cfg, brave=brave, ingest=ingest, firecrawl_budget=g)
    assert stats["enqueued"] == 1 and stats["capped"] >= 1  # room = 1
    brave2, ingest2 = FakeBrave({"python dev": [("https://x.com/job/9", "Backend Engineer")]}), FakeQueue()
    stats = pipeline.run_search(settings=s, db=db, config=cfg, brave=brave2, ingest=ingest2, firecrawl_budget=g)
    assert stats["budget_stopped"] == 1 and brave2.calls == [] and ingest2.sent == []


def test_search_stops_gracefully_when_brave_budget_spent(s, db, profile):
    brave = FakeBrave({"a b": BudgetExceededError("brave", "month", 1, 1), "c d": [(URL, "Engineer")]})
    cfg = FakeConfig([SearchQuery(query="a b"), SearchQuery(query="c d")], profile)
    stats = pipeline.run_search(settings=s, db=db, config=cfg, brave=brave, ingest=FakeQueue())
    assert stats["budget_stopped"] == 1 and stats["queries_failed"] == 0 and brave.calls == ["a b"]


def test_maintenance_skips_requeue_when_budget_spent(s, db):
    g = BudgetGuard(db, "firecrawl", {"day": 1})
    g.reserve()
    stats = pipeline.run_maintenance(settings=s, db=db, ingest=FakeQueue(), notif_queue=FakeQueue(),
                                     firecrawl_budget=g)
    assert stats["requeue_skipped_budget"] == 1 and stats["requeued"] == 0

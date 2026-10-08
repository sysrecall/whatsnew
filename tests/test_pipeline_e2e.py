"""End-to-end pipeline tests: real PostgreSQL, fake external services.

Run with TEST_DATABASE_URL set. These prove the idempotency/retry guarantees of the whole chain:
search -> scrape -> evaluate -> notify, including duplicate deliveries and failures at each stage.
"""

import json

import pytest

from core.errors import LLMOutputError, PermanentError, TransientError
from models.job import DiscoveredJobMessage, ScrapedJobMessage
from models.search_config import SearchQuery
from services import pipeline
from tests.conftest import make_settings
from tests.fakes import (
    FakeBrave, FakeConfig, FakeEvaluator, FakeFirecrawl, FakeNotifier, FakeQueue,
)

URL = "https://boards.example.com/acme/jobs/1"


@pytest.fixture
def s(pg_dsn):
    return make_settings(DATABASE_CONNECTION_STRING=pg_dsn)


def search(s, db, profile, brave, ingest=None):
    ingest = ingest or FakeQueue()
    cfg = FakeConfig([SearchQuery(query=q) for q in brave.by_query], profile)
    stats = pipeline.run_search(settings=s, db=db, config=cfg, brave=brave, ingest=ingest, run_id="run1")
    return stats, ingest


def test_search_filters_dedups_and_never_requeues_known_urls(s, db, profile):
    brave = FakeBrave({"python dev": [(URL + "?utm_source=a", "Backend Engineer"), (URL + "/", "Backend Engineer"),
                                       ("https://x.com/2", "Senior Engineer"), ("http://127.0.0.1/x", "Dev")]})
    stats, ingest = search(s, db, profile, brave)
    assert stats["enqueued"] == 1 and stats["duplicate_in_run"] == 1 and stats["invalid_url"] == 1
    assert stats["filtered"] == 3  # "Senior Engineer" dropped by the ported title filter
    m = ingest.sent[0]
    assert m.url == URL and m.search_query == "python dev" and m.source == "brave" and m.search_run_id == "run1"
    stats2, ingest2 = search(s, db, profile, brave)  # 30 minutes later, Brave returns it again
    assert stats2["enqueued"] == 0 and stats2["duplicate_known"] == 1 and ingest2.sent == []


def test_failed_enqueue_is_recovered_by_next_run(s, db, profile):
    brave = FakeBrave({"python dev": [(URL, "Backend Engineer")]})
    stats, _ = search(s, db, profile, brave, FakeQueue(fail=True))
    assert stats["enqueue_failed"] == 1 and stats["enqueued"] == 0
    with db._tx() as cur:
        cur.execute("UPDATE jobs SET updated_at = now() - interval '10 minutes'")
    stats, ingest = search(s, db, profile, brave)
    assert stats["enqueued"] == 1 and ingest.sent[0].reason == "requeue_stale"


def test_one_failing_query_does_not_stop_others_but_all_failing_raises(s, db, profile):
    brave = FakeBrave({"bad query": TransientError("brave down"), "good query": [(URL, "Engineer")]})
    stats, ingest = search(s, db, profile, brave)
    assert stats["queries_failed"] == 1 and stats["enqueued"] == 1
    with pytest.raises(TransientError):
        search(s, db, profile, FakeBrave({"a b": TransientError("x"), "c d": TransientError("y")}))


def discovered(db, s, profile):
    brave = FakeBrave({"python dev": [(URL, "Backend Engineer")]})
    _, ingest = search(s, db, profile, brave)
    return ingest.sent[0]


def scrape(s, db, msg, fc=None, pub=None, **kw):
    fc, pub = fc or FakeFirecrawl(), pub or FakeQueue()
    out = pipeline.run_scrape(settings=s, db=db, firecrawl=fc, publisher=pub, raw_message=msg.to_json(), **kw)
    return out, fc, pub


def test_scrape_publishes_structured_message_and_is_idempotent(s, db, profile):
    msg = discovered(db, s, profile)
    out, fc, pub = scrape(s, db, msg)
    assert out == "scraped" and fc.calls == 1 and len(pub.sent) == 1
    sb: ScrapedJobMessage = pub.sent[0]
    assert sb.job_id == msg.job_id and sb.search_query == "python dev" and sb.source == "boards.example.com"
    assert sb.content.startswith("# Backend Engineer") and sb.title == "Backend Engineer" and sb.content_hash
    assert sb.discovered_at is not None and sb.scraped_at is not None
    job = db.get_job(msg.job_id)
    assert job["status"] == "evaluation_queued" and job["description"] == sb.content  # raw content kept in DB
    out2, fc2, pub2 = scrape(s, db, msg)  # duplicate delivery of the same queue message
    assert out2.startswith("skipped") and fc2.calls == 0 and pub2.sent == []


def test_scrape_handoff_failure_resumes_without_rescraping(s, db, profile):
    msg = discovered(db, s, profile)
    with pytest.raises(TransientError):
        scrape(s, db, msg, pub=FakeQueue(fail=True))
    assert db.get_job(msg.job_id)["status"] == "scraped"
    out, fc, pub = scrape(s, db, msg)
    assert out == "handoff_resumed" and fc.calls == 0 and len(pub.sent) == 1


def test_scrape_failure_modes(s, db, profile):
    from core.errors import PageGoneError
    msg = discovered(db, s, profile)
    with pytest.raises(TransientError):  # retried by the queue; reason recorded
        scrape(s, db, msg, fc=FakeFirecrawl(error=TransientError("firecrawl 502")))
    j = db.get_job(msg.job_id)
    assert j["status"] == "scrape_failed" and "502" in j["last_error"]
    out, *_ = scrape(s, db, msg, fc=FakeFirecrawl(error=PageGoneError("404")))  # retry finds it gone
    assert out == "closed" and db.get_job(msg.job_id)["status"] == "closed"


def test_permanent_scrape_failure_completes_message_and_is_not_retried(s, db, profile):
    msg = discovered(db, s, profile)
    out, fc, _ = scrape(s, db, msg, fc=FakeFirecrawl(error=PermanentError("blocked 403")))
    assert out == "failed_permanent"
    out2, fc2, _ = scrape(s, db, msg)
    assert out2 == "skipped_exhausted" and fc2.calls == 0


def test_invalid_messages_do_not_poison(s, db):
    out = pipeline.run_scrape(settings=s, db=db, firecrawl=FakeFirecrawl(), publisher=FakeQueue(), raw_message="{oops")
    assert out == "invalid_message"
    bad = DiscoveredJobMessage(job_id="x", url="http://169.254.169.254/", normalized_url="x", search_query="q")
    assert pipeline.run_scrape(settings=s, db=db, firecrawl=FakeFirecrawl(), publisher=FakeQueue(),
                               raw_message=bad.to_json()) == "invalid_url"


@pytest.fixture
def scraped_msg(s, db, profile):
    msg = discovered(db, s, profile)
    _, _, pub = scrape(s, db, msg)
    return pub.sent[0]


def evaluate(s, db, profile, sb, ev=None, nq=None, **kw):
    ev = ev or FakeEvaluator(kw.pop("eval_dict"))
    nq = nq if nq is not None else FakeQueue()
    out = pipeline.run_evaluate(settings=s, db=db, config=FakeConfig([], profile), evaluator=ev, notif_queue=nq,
                                raw_message=sb.to_json(), **kw)
    return out, ev, nq


def test_evaluation_idempotent_one_record_one_notification(s, db, profile, scraped_msg, eval_dict):
    out, ev, nq = evaluate(s, db, profile, scraped_msg, eval_dict=eval_dict)
    assert out == "evaluated" and ev.calls == 1 and len(nq.sent) == 1
    out2, ev2, nq2 = evaluate(s, db, profile, scraped_msg, eval_dict=eval_dict, delivery_count=2)  # redelivery
    assert out2.startswith("skipped") and ev2.calls == 0 and nq2.sent == []
    with db._tx() as cur:
        cur.execute("SELECT (SELECT count(*) FROM evaluations) e, (SELECT count(*) FROM notifications) n, "
                    "(SELECT count(*) FROM jobs) j")
        assert dict(cur.fetchone()) == {"e": 1, "n": 1, "j": 1}
    job = db.get_job(scraped_msg.job_id)
    assert job["decision"] == "strong_match" and job["match_score"] == 88 and job["status"] == "evaluated"


def test_notification_enqueue_failure_never_fails_evaluation_and_sweeper_recovers(s, db, profile, scraped_msg, eval_dict):
    out, _, _ = evaluate(s, db, profile, scraped_msg, eval_dict=eval_dict, nq=FakeQueue(fail=True))
    assert out == "evaluated"
    with db._tx() as cur:
        cur.execute("UPDATE notifications SET updated_at = now() - interval '10 minutes'")
    nq, ingest = FakeQueue(), FakeQueue()
    stats = pipeline.run_maintenance(settings=s, db=db, ingest=ingest, notif_queue=nq)
    assert stats["notifications_redispatched"] == 1 and len(nq.sent) == 1


def test_below_threshold_not_notified_with_recorded_reason(s, db, profile, scraped_msg, eval_dict):
    s2 = make_settings(DATABASE_CONNECTION_STRING=s.database_connection_string, MATCH_NOTIFICATION_THRESHOLD=95)
    out, _, nq = evaluate(s2, db, profile, scraped_msg, eval_dict=eval_dict)
    assert out == "evaluated" and nq.sent == []
    with db._tx() as cur:
        cur.execute("SELECT detail FROM job_events WHERE event='evaluated'")
        assert "below_threshold" in cur.fetchone()["detail"]["notification"]


def test_invalid_llm_output_is_recorded_retried_and_explained(s, db, profile, scraped_msg, eval_dict):
    err = LLMOutputError("invalid after 3 attempts", attempts=3, last_raw="garbage")
    with pytest.raises(LLMOutputError):
        evaluate(s, db, profile, scraped_msg, ev=FakeEvaluator(eval_dict, error=err), delivery_count=1)
    j = db.get_job(scraped_msg.job_id)
    assert j["status"] == "evaluation_failed" and "garbage" in j["last_error"] and j["evaluation_attempts"] == 1
    # Service Bus redelivers: next attempt succeeds, nothing duplicated
    out, _, nq = evaluate(s, db, profile, scraped_msg, eval_dict=eval_dict, delivery_count=2)
    assert out == "evaluated" and len(nq.sent) == 1
    with db._tx() as cur:
        cur.execute("SELECT event, detail FROM job_events WHERE event='evaluation_failed'")
        assert cur.fetchone()["detail"]["will_dead_letter"] is False


def test_final_delivery_marks_dead_letter(s, db, profile, scraped_msg, eval_dict):
    with pytest.raises(TransientError):
        evaluate(s, db, profile, scraped_msg, ev=FakeEvaluator(eval_dict, error=TransientError("gemini 503")),
                 delivery_count=5, max_delivery_count=5)
    with db._tx() as cur:
        cur.execute("SELECT detail FROM job_events WHERE event='evaluation_failed'")
        assert cur.fetchone()["detail"]["will_dead_letter"] is True


def test_same_content_under_another_url_reuses_evaluation_and_does_not_renotify(s, db, profile, scraped_msg, eval_dict):
    evaluate(s, db, profile, scraped_msg, eval_dict=eval_dict)
    brave = FakeBrave({"other query": [("https://mirror.example.org/jobs/77", "Backend Engineer")]})
    _, ingest = search(s, db, profile, brave)
    _, _, pub = scrape(s, db, ingest.sent[0])
    out, ev, nq = evaluate(s, db, profile, pub.sent[0], eval_dict=eval_dict)
    assert out == "evaluated" and ev.calls == 0 and nq.sent == []  # no Gemini call, no 2nd phone buzz
    with db._tx() as cur:
        cur.execute("SELECT count(*) n FROM notifications")
        assert cur.fetchone()["n"] == 1
    assert db.get_job(pub.sent[0].job_id)["duplicate_of"] == scraped_msg.job_id


def test_invalid_scraped_message_goes_to_dead_letter(s, db, profile):
    with pytest.raises(PermanentError):
        pipeline.run_evaluate(settings=s, db=db, config=FakeConfig([], profile), evaluator=FakeEvaluator({}),
                              notif_queue=FakeQueue(), raw_message=json.dumps({"nope": 1}))


def test_notify_sends_once_and_failure_is_isolated(s, db, profile, scraped_msg, eval_dict):
    _, _, nq = evaluate(s, db, profile, scraped_msg, eval_dict=eval_dict)
    raw = nq.sent[0].to_json()
    bad = FakeNotifier(error=TransientError("ntfy 503"))
    assert pipeline.run_notify(settings=s, db=db, notifier=bad, raw_message=raw) == "failed"  # does not raise
    assert db.get_job(scraped_msg.job_id)["status"] == "evaluated"  # pipeline unaffected
    good = FakeNotifier()
    assert pipeline.run_notify(settings=s, db=db, notifier=good, raw_message=raw) == "sent"
    assert pipeline.run_notify(settings=s, db=db, notifier=good, raw_message=raw) == "skipped"  # duplicate delivery
    assert len(good.sent) == 1 and good.sent[0].title == "🔥 Strong Job Match"
    with db._tx() as cur:
        cur.execute("SELECT status, attempts FROM notifications")
        assert dict(cur.fetchone()) == {"status": "sent", "attempts": 2}


def test_maintenance_requeues_lost_ingest_messages(s, db, profile):
    msg = discovered(db, s, profile)
    with db._tx() as cur:
        cur.execute("UPDATE jobs SET queued_at = now() - interval '2 hours'")
    ingest = FakeQueue()
    stats = pipeline.run_maintenance(settings=s, db=db, ingest=ingest, notif_queue=FakeQueue())
    assert stats["requeued"] == 1 and ingest.sent[0].job_id == msg.job_id and ingest.sent[0].reason == "requeue_stale"

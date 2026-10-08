"""Integration tests against a REAL PostgreSQL (set TEST_DATABASE_URL; skipped otherwise)."""

import threading

import pytest

from models.evaluation import LLMEvaluation
from models.job import DiscoveredJobMessage
from services import scoring
from services.database import EvalAction, ScrapeAction
from services.deduplication import dedupe_key, make_job_id, normalize_url
from tests.conftest import make_settings

KW = dict(requeue_after_minutes=30, rescrape_after_days=0, max_scrape_attempts=3)


def disc(url="https://example.com/jobs/1?utm_source=x"):
    n = normalize_url(url)
    return DiscoveredJobMessage(job_id=make_job_id(n), url=url, normalized_url=n, search_query="q",
                                source_domain="example.com")


def test_migration_created_indexes(db):
    with db._tx() as cur:
        cur.execute("SELECT indexname FROM pg_indexes WHERE schemaname='public'")
        names = {r["indexname"] for r in cur.fetchall()}
    for want in ["idx_jobs_url", "idx_jobs_normalized_url", "idx_jobs_company", "idx_jobs_match_score",
                 "idx_jobs_decision", "idx_jobs_discovered_at", "idx_jobs_evaluated_at"]:
        assert want in names


def test_discovery_dedup_across_runs(db):
    m = disc()
    assert db.claim_for_enqueue(m, **KW).enqueue and db.claim_for_enqueue(m, **KW).enqueue is False  # still 'new' <2min
    db.mark_queued(m.job_id)
    assert db.claim_for_enqueue(disc("https://example.com/jobs/1/#frag"), **KW).reason == "duplicate"
    assert db.get_job(m.job_id)["seen_count"] == 3 and db.get_job(m.job_id)["status"] == "queued"


def test_lost_enqueue_and_stale_queue_are_recovered(db):
    m = disc()
    db.claim_for_enqueue(m, **KW)  # inserted but never confirmed
    with db._tx() as cur:
        cur.execute("UPDATE jobs SET updated_at = now() - interval '10 minutes'")
    assert db.claim_for_enqueue(m, **KW).reason == "requeue_stale"
    db.mark_queued(m.job_id)
    with db._tx() as cur:
        cur.execute("UPDATE jobs SET queued_at = now() - interval '1 hour'")
    assert db.claim_for_enqueue(m, **KW).reason == "requeue_stale"


def test_rescrape_only_when_configured(db):
    m = disc()
    db.claim_for_enqueue(m, **KW)
    with db._tx() as cur:
        cur.execute("UPDATE jobs SET status='evaluated', scraped_at = now() - interval '10 days'")
    assert db.claim_for_enqueue(m, **KW).reason == "duplicate"
    assert db.claim_for_enqueue(m, **{**KW, "rescrape_after_days": 7}).reason == "rescrape"
    assert db.get_job(m.job_id)["status"] == "new"


def test_scrape_lease_prevents_double_processing(db):
    m = disc()
    db.claim_for_enqueue(m, **KW)
    g1 = db.begin_scrape(m.job_id, lease_seconds=60, max_attempts=3)
    g2 = db.begin_scrape(m.job_id, lease_seconds=60, max_attempts=3)
    assert g1.action == ScrapeAction.SCRAPE and g2.action == ScrapeAction.BUSY
    db.save_scrape_success(m.job_id, title="T", content="body", content_hash="h", metadata={})
    assert db.begin_scrape(m.job_id, lease_seconds=60, max_attempts=3).action == ScrapeAction.RESUME_HANDOFF
    db.mark_evaluation_queued(m.job_id)
    assert db.begin_scrape(m.job_id, lease_seconds=60, max_attempts=3).action == ScrapeAction.SKIP
    assert db.begin_scrape("missing", lease_seconds=60, max_attempts=3).action == ScrapeAction.MISSING


def test_expired_lease_can_be_taken_over_and_attempts_exhaust(db):
    m = disc()
    db.claim_for_enqueue(m, **KW)
    for _ in range(3):
        assert db.begin_scrape(m.job_id, lease_seconds=60, max_attempts=3).action == ScrapeAction.SCRAPE
        with db._tx() as cur:
            cur.execute("UPDATE jobs SET scrape_lease_until = now() - interval '1 second'")
    assert db.begin_scrape(m.job_id, lease_seconds=60, max_attempts=3).action == ScrapeAction.EXHAUSTED


def test_concurrent_scrape_claims_only_one_winner(db):
    m = disc()
    db.claim_for_enqueue(m, **KW)
    results, barrier = [], threading.Barrier(3)

    def go():
        barrier.wait()
        results.append(db.begin_scrape(m.job_id, lease_seconds=60, max_attempts=3).action)

    ts = [threading.Thread(target=go) for _ in range(3)]
    [t.start() for t in ts]; [t.join() for t in ts]
    assert results.count(ScrapeAction.SCRAPE) == 1


def _scraped(db, url="https://example.com/jobs/1", chash="h1"):
    m = disc(url)
    db.claim_for_enqueue(m, **KW)
    db.begin_scrape(m.job_id, lease_seconds=60, max_attempts=3)
    db.save_scrape_success(m.job_id, title="T", content="body", content_hash=chash, metadata={"a": 1})
    return m.job_id


def _final(eval_dict, profile, job_id, chash="h1", **s):
    return scoring.finalize(LLMEvaluation.model_validate(eval_dict), profile, make_settings(**s), job_id=job_id,
                            content_hash=chash, prompt_version="1.0.0", model="m")


def test_evaluation_is_idempotent_and_notifies_once(db, eval_dict, profile):
    jid = _scraped(db)
    assert db.begin_evaluation(jid, "h1", lease_seconds=60).action == EvalAction.EVALUATE
    assert db.begin_evaluation(jid, "h1", lease_seconds=60).action == EvalAction.BUSY
    ev = _final(eval_dict, profile, jid)
    key = dedupe_key("Example Corp", "Backend Engineer")
    r1 = db.save_evaluation(ev, dedupe_key=key, provider="ntfy", wants_notification=True)
    r2 = db.save_evaluation(ev, dedupe_key=key, provider="ntfy", wants_notification=True)  # redelivery
    assert r1.inserted and not r2.inserted and r1.evaluation_id == r2.evaluation_id
    assert r1.notification_id == r2.notification_id and r1.notification_reason == "queued" and r2.notification_reason == "already_exists"
    with db._tx() as cur:
        cur.execute("SELECT (SELECT count(*) FROM evaluations) e, (SELECT count(*) FROM notifications) n")
        assert dict(cur.fetchone()) == {"e": 1, "n": 1}
    job = db.get_job(jid)
    assert job["status"] == "evaluated" and job["decision"] == "strong_match" and job["match_score"] == 88
    assert job["company"] == "Example Corp" and job["work_mode"] == "remote"
    assert db.begin_evaluation(jid, "h1", lease_seconds=60).action == EvalAction.SKIP_DONE
    assert db.begin_evaluation(jid, "other", lease_seconds=60).action == EvalAction.SKIP_STALE
    assert db.begin_evaluation(jid, "h1", lease_seconds=60, force=True).action == EvalAction.EVALUATE


def test_stored_row_has_full_evaluation_and_columns(db, eval_dict, profile):
    jid = _scraped(db)
    db.begin_evaluation(jid, "h1", lease_seconds=60)
    db.save_evaluation(_final(eval_dict, profile, jid), dedupe_key=None, provider="ntfy", wants_notification=False,
                       notification_block_reason="below_threshold")
    with db._tx() as cur:
        cur.execute("SELECT * FROM evaluations")
        e = cur.fetchone()
    assert e["full_evaluation"]["llm"]["job"]["title"] == "Backend Engineer"
    assert e["skills_match"] == 90 and e["salary_result"].startswith("150000-190000") and "compatibility=unclear" in e["visa_result"]
    assert e["reason"] == "Strong Python backend match."


def test_duplicate_posting_does_not_notify_twice(db, eval_dict, profile):
    a, b = _scraped(db, "https://example.com/jobs/1", "h1"), _scraped(db, "https://other.com/careers/9", "h2")
    key = dedupe_key("Example Corp", "Backend Engineer")
    for jid, ch in ((a, "h1"), (b, "h2")):
        db.begin_evaluation(jid, ch, lease_seconds=60)
    ra = db.save_evaluation(_final(eval_dict, profile, a, "h1"), dedupe_key=key, provider="ntfy", wants_notification=True)
    rb = db.save_evaluation(_final(eval_dict, profile, b, "h2"), dedupe_key=key, provider="ntfy", wants_notification=True)
    assert ra.notification_id and rb.notification_id is None and rb.notification_reason == "duplicate_posting"
    assert rb.similar_to_job_id == a and db.get_job(b)["duplicate_of"] == a


def test_reusable_evaluation_by_content_hash(db, eval_dict, profile):
    a = _scraped(db, "https://example.com/jobs/1", "same")
    db.begin_evaluation(a, "same", lease_seconds=60)
    ev = _final(eval_dict, profile, a, "same")
    db.save_evaluation(ev, dedupe_key=None, provider="x", wants_notification=False)
    hit = db.find_reusable_evaluation(content_hash="same", profile_hash=ev.profile_hash, prompt_version="1.0.0", model="m")
    assert hit and hit[0] == a and hit[1]["match_score"] == 88
    assert db.find_reusable_evaluation(content_hash="same", profile_hash="different", prompt_version="1.0.0", model="m") is None


def test_notification_claim_send_and_retry_states(db, eval_dict, profile):
    jid = _scraped(db)
    db.begin_evaluation(jid, "h1", lease_seconds=60)
    r = db.save_evaluation(_final(eval_dict, profile, jid), dedupe_key=None, provider="ntfy", wants_notification=True)
    c = db.claim_notification(r.notification_id, lease_seconds=60, max_attempts=3)
    assert c and c.attempts == 1
    assert db.claim_notification(r.notification_id, lease_seconds=60, max_attempts=3) is None  # leased
    db.mark_notification_failed(r.notification_id, "boom")
    assert db.claim_notification(r.notification_id, lease_seconds=60, max_attempts=3).attempts == 2
    db.mark_notification_sent(r.notification_id, "abc")
    assert db.claim_notification(r.notification_id, lease_seconds=60, max_attempts=3) is None
    assert db.get_notification_payload(jid, r.evaluation_id)["title"] == "Backend Engineer"


def test_maintenance_requeue_and_expire(db):
    m = disc()
    db.claim_for_enqueue(m, **KW)
    db.mark_queued(m.job_id)
    assert db.claim_jobs_for_requeue(stale_minutes=30, max_scrape_attempts=3) == []
    with db._tx() as cur:
        cur.execute("UPDATE jobs SET queued_at = now() - interval '2 hours'")
    rows = db.claim_jobs_for_requeue(stale_minutes=30, max_scrape_attempts=3)
    assert [r["id"] for r in rows] == [m.job_id] and db.get_job(m.job_id)["status"] == "new"
    with db._tx() as cur:
        cur.execute("UPDATE jobs SET status='evaluated', discovered_at = now() - interval '90 days', scraped_at=NULL")
    assert db.expire_old_jobs(45) == 1 and db.get_job(m.job_id)["status"] == "expired"

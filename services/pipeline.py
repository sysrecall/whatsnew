"""Stage orchestration. The Azure trigger functions are thin wrappers around these.

Each ``run_*`` takes explicit dependencies, so every stage is unit-testable with fakes
and no Azure runtime. Error contract per stage:

* returns normally  -> the platform completes/deletes the message
* raises            -> the platform retries the message (queue: ``maxDequeueCount`` then
                       ``<queue>-poison``; Service Bus: ``maxDeliveryCount`` then dead-letter)
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from pydantic import ValidationError

from core.config import Settings
from core.errors import (
    BudgetExceededError, ConfigError, InvalidUrlError, LLMOutputError, PageGoneError, PermanentError, PipelineError,
    RateLimitedError, TransientError,
)
from core.logging import StageLogger, timed
from models.evaluation import FinalEvaluation
from models.job import DiscoveredJobMessage, NotificationMessage, ScrapedJobMessage
from services import scoring
from services.database import EvalAction, ScrapeAction
from services.deduplication import (
    RunDeduper, clean_url, content_hash, dedupe_key, make_job_id, normalize_url, url_domain,
)
from services.notifications import format_notification
from services.search_filter import filter_hits

search_log = StageLogger("search")
scrape_log = StageLogger("scrape")
eval_log = StageLogger("evaluate")
notify_log = StageLogger("notify")
maint_log = StageLogger("maintenance")


# ======================================================================= A. search
def run_search(*, settings: Settings, db: Any, config: Any, brave: Any, ingest: Any,
               run_id: str | None = None, firecrawl_budget: Any | None = None) -> dict[str, int]:
    run_id = run_id or uuid.uuid4().hex[:12]
    queries = config.search_queries()
    stats = dict(queries=len(queries), queries_failed=0, raw=0, filtered=0, invalid_url=0,
                 duplicate_in_run=0, duplicate_known=0, enqueued=0, enqueue_failed=0, capped=0,
                 budget_stopped=0)
    seen = RunDeduper()
    budget = settings.search_max_new_jobs_per_run
    last_error: Exception | None = None

    # Don't discover more work than the Firecrawl budget can pay for. Jobs already waiting to be
    # scraped count against what is left, so a backlog can never outgrow the budget.
    if firecrawl_budget is not None and firecrawl_budget.enabled:
        room = (firecrawl_budget.remaining() or 0) - db.count_pending_scrapes()
        if room <= 0:
            stats["budget_stopped"] = 1
            search_log.warning("search.skipped_firecrawl_budget", run_id=run_id,
                               remaining=firecrawl_budget.remaining(), pending=db.count_pending_scrapes())
            return stats
        budget = min(budget, room) if budget else room

    for q in queries:
        qlog = search_log
        with timed() as t:
            try:
                hits = brave.search(q)
            except BudgetExceededError as exc:
                stats["budget_stopped"] = 1
                qlog.warning("search.brave_budget_exhausted", run_id=run_id, error=str(exc))
                break  # remaining queries would all be denied too
            except PipelineError as exc:
                stats["queries_failed"] += 1
                last_error = exc
                qlog.error("search.query_failed", run_id=run_id, query=q.query, error=str(exc))
                continue
        stats["raw"] += len(hits)
        kw = q.exclude_title_keywords if q.exclude_title_keywords is not None else settings.title_exclude_keywords
        kept, dropped = filter_hits(hits, exclude_title_keywords=kw,
                                    blocked_domains=settings.search_blocked_domains,
                                    allowed_domains=settings.search_allowed_domains)
        stats["filtered"] += len(kept)
        new_for_query = 0

        for hit in kept:
            if budget and stats["enqueued"] >= budget:
                stats["capped"] += 1
                continue
            try:
                norm = normalize_url(hit.url)
            except InvalidUrlError:
                stats["invalid_url"] += 1
                continue
            if not seen.add(norm):
                stats["duplicate_in_run"] += 1
                continue
            job_id = make_job_id(norm)
            msg = DiscoveredJobMessage(
                job_id=job_id, url=clean_url(hit.url), normalized_url=norm, source="brave",
                source_domain=url_domain(norm), search_query=q.query, search_location=q.location,
                search_run_id=run_id, title_hint=hit.title[:300] or None,
                snippet=hit.description[:500] or None, rank=hit.rank,
            )
            claim = db.claim_for_enqueue(
                msg, requeue_after_minutes=settings.requeue_stale_after_minutes,
                rescrape_after_days=settings.rescrape_after_days,
                max_scrape_attempts=settings.max_scrape_attempts)
            if not claim.enqueue:
                stats["duplicate_known"] += 1
                continue
            msg.reason = claim.reason
            try:
                ingest.send_discovered(msg)
            except TransientError as exc:
                # Row stays 'new'; the next run / maintenance sweep re-enqueues it.
                stats["enqueue_failed"] += 1
                search_log.bind(job_id).error("search.enqueue_failed", error=str(exc))
                continue
            db.mark_queued(job_id)
            stats["enqueued"] += 1
            new_for_query += 1
            search_log.bind(job_id).info("search.enqueued", run_id=run_id, query=q.query, url=msg.url,
                                         reason=claim.reason, rank=hit.rank)

        search_log.info("search.query_done", run_id=run_id, query=q.query, raw=len(hits), kept=len(kept),
                        dropped=dropped, new=new_for_query, duration_ms=t["ms"])

    search_log.info("search.run_done", run_id=run_id, **stats)
    if stats["queries_failed"] == stats["queries"] and last_error and not stats["budget_stopped"]:
        raise last_error  # every query failed: make the timer invocation visibly fail
    return stats


# ======================================================================= B. scrape
def _scraped_message_from_job(settings: Settings, job: dict[str, Any], *, attempt: int,
                              duration_ms: float | None = None, reevaluate: bool = False) -> ScrapedJobMessage:
    content = job["description"] or ""
    cap = settings.max_servicebus_body_chars
    return ScrapedJobMessage(
        job_id=job["id"], url=job["url"], normalized_url=job["normalized_url"], title=job["title"] or "",
        source=job["url_domain"] or "", search_query=job["search_query"] or "",
        discovered_at=job["discovered_at"], scraped_at=job["scraped_at"] or datetime.now(timezone.utc),
        content=content[:cap], content_truncated=len(content) > cap,
        content_hash=job["content_hash"], content_length=len(content), scrape_duration_ms=duration_ms,
        scrape_attempt=attempt, reevaluate=reevaluate, metadata=job.get("scrape_metadata") or {},
    )


def run_scrape(*, settings: Settings, db: Any, firecrawl: Any, publisher: Any, raw_message: str,
               dequeue_count: int = 1, max_dequeue_count: int = 5,
               firecrawl_budget: Any | None = None) -> str:
    """Returns an outcome label (useful for tests/logs)."""
    try:
        msg = DiscoveredJobMessage.model_validate_json(raw_message)
    except (ValidationError, ValueError) as exc:
        scrape_log.error("scrape.invalid_message", error=str(exc), raw=raw_message[:300])
        return "invalid_message"  # retrying a malformed message can never help

    try:
        validated = normalize_url(msg.url)
    except InvalidUrlError as exc:
        scrape_log.bind(msg.job_id).error("scrape.invalid_url", url=msg.url, error=str(exc))
        db.save_scrape_failure(msg.job_id, f"invalid url: {exc}", exhaust_attempts_to=settings.max_scrape_attempts)
        return "invalid_url"
    job_id = make_job_id(validated)  # never trust the id in the message
    log = scrape_log.bind(job_id)
    log.info("scrape.received", url=msg.url, query=msg.search_query, dequeue_count=dequeue_count,
             reason=msg.reason, discovered_at=msg.discovered_at)

    if firecrawl_budget is not None and firecrawl_budget.exhausted():
        # Checked BEFORE claiming the job: no attempt is consumed, the message completes (so it can't
        # be poisoned), and `maintenance` re-queues the job once budget is available again.
        log.warning("scrape.deferred_budget", remaining=0)
        db.record_event(job_id, "scrape", "deferred_budget", {"reason": "firecrawl budget exhausted"})
        return "deferred_budget"

    gate = db.begin_scrape(job_id, lease_seconds=settings.scrape_lease_seconds,
                           max_attempts=settings.max_scrape_attempts)
    if gate.action == ScrapeAction.BUSY:
        raise TransientError(f"job {job_id} is being scraped by another worker")
    if gate.action == ScrapeAction.RESUME_HANDOFF:
        job = db.get_job(job_id)
        publisher.publish(_scraped_message_from_job(settings, job, attempt=gate.attempts))
        db.mark_evaluation_queued(job_id)
        log.info("scrape.handoff_resumed")
        return "handoff_resumed"
    if gate.action != ScrapeAction.SCRAPE:
        log.info("scrape.skipped", action=gate.action.value, status=gate.status, attempts=gate.attempts)
        return f"skipped_{gate.action.value}"

    final_attempt = dequeue_count >= max_dequeue_count
    try:
        with timed() as t:
            result = firecrawl.scrape(msg.url, job_id=job_id)
    except BudgetExceededError as exc:  # budget ran out between the pre-check and a (retry) call
        db.release_scrape(job_id)
        log.warning("scrape.deferred_budget", error=str(exc), period=exc.period, limit=exc.limit, used=exc.used)
        return "deferred_budget"
    except PageGoneError as exc:
        db.save_scrape_failure(job_id, str(exc), closed=True)
        log.info("scrape.page_gone", error=str(exc), duration_ms=t.get("ms"))
        return "closed"
    except PermanentError as exc:
        db.save_scrape_failure(job_id, str(exc), exhaust_attempts_to=settings.max_scrape_attempts)
        log.error("scrape.failed_permanent", error=str(exc), duration_ms=t.get("ms"))
        return "failed_permanent"
    except TransientError as exc:
        db.save_scrape_failure(job_id, str(exc))
        log.warning("scrape.failed_transient", error=str(exc), duration_ms=t.get("ms"),
                    dequeue_count=dequeue_count, will_poison=final_attempt)
        raise

    content = result.markdown.strip()[: settings.max_content_chars]
    chash = content_hash(content)
    title = result.title or msg.title_hint or ""
    metadata = {**result.metadata, "firecrawl_attempts": result.attempts, "final_url": result.final_url,
                "search_rank": msg.rank, "search_run_id": msg.search_run_id}
    db.save_scrape_success(job_id, title=title, content=content, content_hash=chash, metadata=metadata)
    log.info("scrape.succeeded", duration_ms=t["ms"], chars=len(content), firecrawl_attempts=result.attempts,
             content_hash=chash[:12])

    job = db.get_job(job_id)
    publisher.publish(_scraped_message_from_job(settings, job, attempt=gate.attempts, duration_ms=t["ms"]))
    db.mark_evaluation_queued(job_id)
    log.info("scrape.published_to_service_bus")
    return "scraped"


# ======================================================================= C. evaluate
def _reuse(stored: dict[str, Any], *, job_id: str, from_job: str, now: datetime) -> FinalEvaluation:
    data = dict(stored)
    data.update(job_id=job_id, reused_from_job_id=None if from_job == job_id else from_job, evaluated_at=now.isoformat())
    return FinalEvaluation.model_validate(data)


def run_evaluate(*, settings: Settings, db: Any, config: Any, evaluator: Any, notif_queue: Any,
                 raw_message: str, delivery_count: int = 1, max_delivery_count: int = 5) -> str:
    try:
        msg = ScrapedJobMessage.model_validate_json(raw_message)
    except (ValidationError, ValueError) as exc:
        eval_log.error("evaluate.invalid_message", error=str(exc), raw=raw_message[:300])
        raise PermanentError(f"invalid scraped-job message: {exc}") from exc  # -> dead-letter

    job_id = msg.job_id
    log = eval_log.bind(job_id)
    log.info("evaluate.received", url=msg.url, delivery_count=delivery_count, content_hash=msg.content_hash[:12],
             search_query=msg.search_query, reevaluate=msg.reevaluate)

    gate = db.begin_evaluation(job_id, msg.content_hash, lease_seconds=settings.evaluation_lease_seconds,
                               force=msg.reevaluate)
    if gate.action == EvalAction.BUSY:
        raise TransientError(f"job {job_id} is being evaluated by another worker")
    if gate.action != EvalAction.EVALUATE:
        log.info("evaluate.skipped", action=gate.action.value, status=gate.status)
        return f"skipped_{gate.action.value}"

    final = delivery_count >= max_delivery_count
    try:
        profile = config.profile()
        now = datetime.now(timezone.utc)
        reuse = db.find_reusable_evaluation(
            content_hash=msg.content_hash, profile_hash=profile.profile_hash(),
            prompt_version=evaluator.prompt_version, model=settings.gemini_model)
        if reuse:
            ev = _reuse(reuse[1], job_id=job_id, from_job=reuse[0], now=now)
            log.info("evaluate.reused_existing", reused_from=reuse[0], gemini_calls_saved=1)
        else:
            outcome = evaluator.evaluate(
                job_id=job_id, profile=profile, job_text=msg.content, url=msg.url, page_title=msg.title,
                search_query=msg.search_query, source=msg.source,
                discovered_at=msg.discovered_at.isoformat() if msg.discovered_at else None,
                scraped_at=msg.scraped_at.isoformat())
            ev = scoring.finalize(outcome.evaluation, profile, settings, job_id=job_id,
                                  content_hash=msg.content_hash, prompt_version=outcome.prompt_version,
                                  model=outcome.model, attempts=outcome.attempts)

        key = dedupe_key(ev.llm.company.name or ev.llm.job.company, ev.llm.job.title)
        notify, why = scoring.should_notify(ev, settings)
        if notify and settings.notification_provider in ("", "none"):
            notify, why = False, "provider_disabled"
        saved = db.save_evaluation(ev, dedupe_key=key, provider=settings.notification_provider,
                                   wants_notification=notify, notification_block_reason=None if notify else why)
    except (TransientError, PermanentError, LLMOutputError, ConfigError, ValidationError) as exc:
        _record_eval_failure(db, log, job_id, exc, delivery_count, final)
        raise
    except Exception as exc:  # unexpected bug: still leave an explanation behind
        _record_eval_failure(db, log, job_id, exc, delivery_count, final)
        raise

    log.info("evaluate.saved", evaluation_id=saved.evaluation_id, score=ev.match_score, decision=ev.decision.value,
             confidence=ev.confidence, attempts=ev.attempts, adjustments=ev.scoring.adjustments,
             notification=saved.notification_reason, similar_to=saved.similar_to_job_id,
             injection=ev.llm.data_quality.prompt_injection_detected)
    if not notify:
        log.info("notify.not_sent", reason=why)

    if saved.notification_id is not None and saved.notification_reason == "queued":
        try:  # best effort: the maintenance sweeper re-dispatches anything that slips through
            notif_queue.send_notification(NotificationMessage(
                job_id=job_id, notification_id=saved.notification_id, evaluation_id=saved.evaluation_id))
        except Exception as exc:  # noqa: BLE001 - must never fail the evaluation
            log.warning("notify.enqueue_failed", error=str(exc))
    elif saved.notification_reason == "duplicate_posting":
        log.info("notify.not_sent", reason="duplicate_posting", similar_to=saved.similar_to_job_id)
    return "evaluated"


def _record_eval_failure(db: Any, log: StageLogger, job_id: str, exc: Exception, delivery_count: int,
                         final: bool) -> None:
    kind = type(exc).__name__
    detail = f"{kind}: {exc}"
    if isinstance(exc, LLMOutputError) and exc.last_raw:
        detail += f" | last_raw={exc.last_raw[:300]!r}"
    log.error("evaluate.failed", error=detail, delivery_count=delivery_count, will_dead_letter=final,
              llm_attempts=getattr(exc, "attempts", None))
    try:
        db.save_evaluation_failure(job_id, detail, delivery_count=delivery_count, final=final)
    except Exception as inner:  # noqa: BLE001
        log.error("evaluate.failure_not_recorded", error=str(inner))


# ======================================================================= D. notify
def run_notify(*, settings: Settings, db: Any, notifier: Any, raw_message: str) -> str:
    try:
        msg = NotificationMessage.model_validate_json(raw_message)
    except (ValidationError, ValueError) as exc:
        notify_log.error("notify.invalid_message", error=str(exc))
        return "invalid_message"
    log = notify_log.bind(msg.job_id)

    claim = db.claim_notification(msg.notification_id, lease_seconds=settings.notification_lease_seconds,
                                  max_attempts=settings.notification_max_attempts)
    if claim is None:
        log.info("notify.skipped", reason="already_sent_in_progress_or_exhausted")
        return "skipped"
    payload = db.get_notification_payload(claim.job_id, claim.evaluation_id)
    if payload is None:
        db.mark_notification_failed(claim.notification_id, "job/evaluation row missing")
        log.error("notify.payload_missing")
        return "failed"
    try:
        with timed() as t:
            note = format_notification(payload)
            mid = notifier.send(note)
    except PipelineError as exc:
        db.mark_notification_failed(claim.notification_id, str(exc))
        log.warning("notify.failed", provider=notifier.name, attempt=claim.attempts, error=str(exc),
                    duration_ms=t.get("ms"))
        return "failed"  # deliberately NOT raised: the sweeper retries; the pipeline is unaffected
    db.mark_notification_sent(claim.notification_id, mid)
    log.info("notify.sent", provider=notifier.name, attempt=claim.attempts, duration_ms=t["ms"], score=payload["match_score"])
    return "sent"


# ======================================================================= E. maintenance
def run_maintenance(*, settings: Settings, db: Any, ingest: Any, notif_queue: Any,
                    firecrawl_budget: Any | None = None) -> dict[str, int]:
    stats = dict(requeued=0, requeue_failed=0, notifications_redispatched=0, expired=0, requeue_skipped_budget=0)

    stale: list[dict[str, Any]] = []
    if firecrawl_budget is not None and firecrawl_budget.exhausted():
        stats["requeue_skipped_budget"] = 1  # re-queueing would only churn; resumes when budget resets
        maint_log.warning("maintenance.requeue_skipped_firecrawl_budget")
    else:
        limit = 100
        if firecrawl_budget is not None and firecrawl_budget.enabled:
            limit = max(0, min(limit, firecrawl_budget.remaining() or 0))
        if limit:
            stale = db.claim_jobs_for_requeue(stale_minutes=settings.requeue_stale_after_minutes,
                                              max_scrape_attempts=settings.max_scrape_attempts, limit=limit)

    for row in stale:
        msg = DiscoveredJobMessage(
            job_id=row["id"], url=row["url"], normalized_url=row["normalized_url"],
            source_domain=row["url_domain"] or "", source=row["source"] or "brave",
            search_query=row["search_query"] or "", search_location=row["search_location"],
            title_hint=row["title"] or None, discovered_at=row["discovered_at"], reason="requeue_stale")
        try:
            ingest.send_discovered(msg)
            db.mark_queued(row["id"])
            stats["requeued"] += 1
            maint_log.bind(row["id"]).info("maintenance.requeued", previous_status=row["status"])
        except TransientError as exc:
            stats["requeue_failed"] += 1
            maint_log.bind(row["id"]).error("maintenance.requeue_failed", error=str(exc))

    for n in db.notifications_needing_dispatch(older_than_seconds=300, max_attempts=settings.notification_max_attempts):
        try:
            notif_queue.send_notification(NotificationMessage(
                job_id=n["job_id"], notification_id=n["notification_id"], evaluation_id=n["evaluation_id"]))
            stats["notifications_redispatched"] += 1
        except TransientError as exc:
            maint_log.bind(n["job_id"]).warning("maintenance.notify_redispatch_failed", error=str(exc))

    stats["expired"] = db.expire_old_jobs(settings.expire_after_days)
    maint_log.info("maintenance.done", **stats, **{f"jobs_{k}": v for k, v in db.status_counts().items()})
    return stats

"""PostgreSQL access layer.

Why PostgreSQL (see docs/ARCHITECTURE.md for the longer rationale): the pipeline's
correctness depends on atomic claim/upsert semantics (``INSERT .. ON CONFLICT``,
``UPDATE .. WHERE status IN (..) RETURNING``, advisory locks), the evaluation is rich
JSON that we want to both store whole (JSONB) and query by column, and you want ad-hoc
SQL over your job history. Azure Database for PostgreSQL Flexible Server (Burstable)
is ~USD 13/month.

Concurrency model: *leases*. A stage claims a job with a conditional UPDATE that also
stamps ``*_lease_until = now() + N s``. A duplicate delivery of the same message either
finds the row in a later state (skip) or finds a live lease (retry later); a crashed
worker's lease simply expires. All clocks are the database's (``now()``), never the
workers'.
"""

from __future__ import annotations

import json
from contextlib import contextmanager
from dataclasses import dataclass
from enum import Enum
from typing import Any, Iterator

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from core.config import Settings
from core.errors import ConfigError, TransientError
from models.evaluation import FinalEvaluation
from models.job import DiscoveredJobMessage, JobStatus
from services import scoring


# ------------------------------------------------------------------ result types
class ScrapeAction(str, Enum):
    SCRAPE = "scrape"  # lease acquired, go scrape
    RESUME_HANDOFF = "resume_handoff"  # content already saved, only the SB hand-off is missing
    SKIP = "skip"  # already past the scrape stage
    BUSY = "busy"  # another worker holds a live lease -> retry later
    EXHAUSTED = "exhausted"  # attempt budget used up
    MISSING = "missing"  # no such job row


class EvalAction(str, Enum):
    EVALUATE = "evaluate"
    SKIP_DONE = "skip_done"  # already evaluated for this content
    SKIP_STALE = "skip_stale"  # message is about older content than what is stored
    BUSY = "busy"
    MISSING = "missing"


@dataclass
class ClaimResult:
    enqueue: bool
    reason: str  # new | requeue_stale | retry_failed | rescrape | duplicate


@dataclass
class ScrapeGate:
    action: ScrapeAction
    attempts: int = 0
    status: str | None = None


@dataclass
class EvalGate:
    action: EvalAction
    attempts: int = 0
    status: str | None = None


@dataclass
class SaveResult:
    evaluation_id: int
    inserted: bool
    notification_id: int | None
    notification_reason: str
    similar_to_job_id: str | None


@dataclass
class NotificationClaim:
    notification_id: int
    job_id: str
    evaluation_id: int
    attempts: int
    provider: str


class Database:
    def __init__(self, settings: Settings, pool: ConnectionPool | None = None):
        self._s = settings
        if pool is None:
            if not settings.database_connection_string:
                raise ConfigError("DATABASE_CONNECTION_STRING is not set")
            pool = ConnectionPool(
                settings.database_connection_string,
                min_size=0,
                max_size=settings.db_pool_max_size,
                timeout=settings.db_connect_timeout_seconds,
                kwargs={"row_factory": dict_row, "connect_timeout": settings.db_connect_timeout_seconds},
                open=True,
                check=ConnectionPool.check_connection,  # drop stale connections after idle
                max_idle=300,
            )
        self._pool = pool

    def close(self) -> None:
        self._pool.close()

    @contextmanager
    def _tx(self) -> Iterator[psycopg.Cursor]:
        """One transaction. Connection-level problems become TransientError so the
        queue retries the message (writes are idempotent, so retry is always safe)."""
        try:
            with self._pool.connection() as conn:
                with conn.cursor() as cur:
                    yield cur
        except (psycopg.OperationalError, psycopg.InterfaceError, TimeoutError) as exc:
            raise TransientError(f"database unavailable: {exc}") from exc
        except Exception as exc:  # pool timeout etc.
            if exc.__class__.__name__ == "PoolTimeout":
                raise TransientError(f"database pool timeout: {exc}") from exc
            raise

    # ============================================================ discovery
    def claim_for_enqueue(
        self,
        msg: DiscoveredJobMessage,
        *,
        requeue_after_minutes: int,
        rescrape_after_days: int,
        max_scrape_attempts: int,
    ) -> ClaimResult:
        """Atomically decide whether this discovery should produce a queue message.

        New URL            -> insert row ('new'), enqueue.
        Seen before        -> bump ``seen_count``; enqueue only if the earlier message is
                              provably lost/stale, a failed scrape is retryable, or the
                              configured re-scrape age has passed. Otherwise: duplicate.
        """
        with self._tx() as cur:
            cur.execute(
                """
                INSERT INTO jobs (id, url, normalized_url, url_domain, title, source, search_query,
                                  search_location, search_run_id, status, discovered_at)
                VALUES (%(id)s, %(url)s, %(norm)s, %(domain)s, %(title)s, %(source)s, %(q)s,
                        %(loc)s, %(run)s, 'new', %(disc)s)
                ON CONFLICT (id) DO NOTHING
                RETURNING id
                """,
                {
                    "id": msg.job_id, "url": msg.url, "norm": msg.normalized_url,
                    "domain": msg.source_domain, "title": msg.title_hint or "", "source": msg.source,
                    "q": msg.search_query, "loc": msg.search_location, "run": msg.search_run_id,
                    "disc": msg.discovered_at,
                },
            )
            if cur.fetchone():
                self._event(cur, msg.job_id, "search", "discovered",
                            {"query": msg.search_query, "url": msg.url})
                return ClaimResult(True, "new")

            cur.execute(
                """
                SELECT status, scrape_attempts,
                  (updated_at < now() - interval '2 minutes')                               AS settled,
                  (queued_at  < now() - make_interval(mins => %(mins)s))                    AS queue_stale,
                  (updated_at < now() - make_interval(mins => %(mins)s))                    AS idle_stale,
                  (%(days)s > 0 AND COALESCE(scraped_at, discovered_at)
                       < now() - make_interval(days => %(days)s))                           AS rescrape_due
                FROM jobs WHERE id = %(id)s FOR UPDATE
                """,
                {"id": msg.job_id, "mins": requeue_after_minutes, "days": rescrape_after_days},
            )
            row = cur.fetchone()
            cur.execute(
                "UPDATE jobs SET last_seen_at = now(), seen_count = seen_count + 1 WHERE id = %s",
                (msg.job_id,),
            )
            status = row["status"]
            reason: str | None = None
            if row["rescrape_due"] and status in ("evaluated", "closed", "scrape_failed", "evaluation_failed", "expired"):
                reason = "rescrape"
            elif status == "new" and row["settled"]:
                reason = "requeue_stale"  # previous run claimed it but never confirmed the enqueue
            elif status == "queued" and row["queue_stale"]:
                reason = "requeue_stale"  # message presumably lost / poisoned
            elif status == "scrape_failed" and row["idle_stale"] and row["scrape_attempts"] < max_scrape_attempts:
                reason = "retry_failed"

            if reason is None:
                return ClaimResult(False, "duplicate")

            cur.execute(
                """UPDATE jobs SET status = 'new', updated_at = now(),
                          scrape_attempts = CASE WHEN %s = 'rescrape' THEN 0 ELSE scrape_attempts END
                   WHERE id = %s""",
                (reason, msg.job_id),
            )
            self._event(cur, msg.job_id, "search", f"requeue:{reason}", {"previous_status": status})
            return ClaimResult(True, reason)

    def mark_queued(self, job_id: str) -> None:
        """Confirm the ingest message exists. No-op if a scraper already picked the job up."""
        with self._tx() as cur:
            cur.execute(
                "UPDATE jobs SET status = 'queued', queued_at = now(), updated_at = now() "
                "WHERE id = %s AND status = 'new'",
                (job_id,),
            )

    # ============================================================ scrape stage
    def begin_scrape(self, job_id: str, *, lease_seconds: int, max_attempts: int) -> ScrapeGate:
        with self._tx() as cur:
            cur.execute(
                """
                UPDATE jobs SET status = 'scraping', scrape_attempts = scrape_attempts + 1,
                       scrape_lease_until = now() + make_interval(secs => %s), updated_at = now()
                WHERE id = %s AND scrape_attempts < %s
                  AND (status IN ('new','queued','scrape_failed')
                       OR (status = 'scraping' AND scrape_lease_until < now()))
                RETURNING scrape_attempts
                """,
                (lease_seconds, job_id, max_attempts),
            )
            row = cur.fetchone()
            if row:
                return ScrapeGate(ScrapeAction.SCRAPE, row["scrape_attempts"], "scraping")

            cur.execute("SELECT status, scrape_attempts, (scrape_lease_until < now()) AS lease_expired "
                        "FROM jobs WHERE id = %s", (job_id,))
            cur_row = cur.fetchone()
            if not cur_row:
                return ScrapeGate(ScrapeAction.MISSING)
            status, attempts = cur_row["status"], cur_row["scrape_attempts"]
            if status == "scraped":
                return ScrapeGate(ScrapeAction.RESUME_HANDOFF, attempts, status)
            if status == "scraping" and cur_row["lease_expired"]:
                # Lease lapsed and the attempt budget is spent: fail it so it can never stay stuck.
                cur.execute("UPDATE jobs SET status = 'scrape_failed', scrape_lease_until = NULL, updated_at = now(),"
                            " last_error = 'scrape attempts exhausted (worker lease expired)', last_error_at = now() "
                            "WHERE id = %s", (job_id,))
                self._event(cur, job_id, "scrape", "scrape_failed", {"error": "attempts exhausted"})
                return ScrapeGate(ScrapeAction.EXHAUSTED, attempts, "scrape_failed")
            if status == "scraping":
                return ScrapeGate(ScrapeAction.BUSY, attempts, status)
            if status in ("new", "queued", "scrape_failed") and attempts >= max_attempts:
                return ScrapeGate(ScrapeAction.EXHAUSTED, attempts, status)
            return ScrapeGate(ScrapeAction.SKIP, attempts, status)

    def save_scrape_success(self, job_id: str, *, title: str, content: str, content_hash: str,
                            metadata: dict[str, Any]) -> None:
        with self._tx() as cur:
            cur.execute(
                """
                UPDATE jobs SET status = 'scraped', description = %s, content_hash = %s,
                       title = COALESCE(NULLIF(%s, ''), title), scrape_metadata = %s,
                       scraped_at = now(), scrape_lease_until = NULL, last_error = NULL,
                       updated_at = now()
                WHERE id = %s
                """,
                (content, content_hash, title, Jsonb(metadata), job_id),
            )
            self._event(cur, job_id, "scrape", "scraped",
                        {"chars": len(content), "content_hash": content_hash[:12]})

    def mark_evaluation_queued(self, job_id: str) -> None:
        with self._tx() as cur:
            cur.execute(
                "UPDATE jobs SET status = 'evaluation_queued', updated_at = now() "
                "WHERE id = %s AND status = 'scraped'",
                (job_id,),
            )

    def save_scrape_failure(self, job_id: str, error: str, *, closed: bool = False,
                            exhaust_attempts_to: int | None = None) -> None:
        """Record a failed scrape. ``closed`` => the posting is gone. ``exhaust_attempts_to``
        makes a permanent failure non-retryable without waiting for the attempt budget."""
        with self._tx() as cur:
            cur.execute(
                """
                UPDATE jobs SET status = %s, last_error = %s, last_error_at = now(),
                       scrape_lease_until = NULL, updated_at = now(),
                       closed_at = CASE WHEN %s THEN now() ELSE closed_at END,
                       scrape_attempts = GREATEST(scrape_attempts, COALESCE(%s, 0))
                WHERE id = %s
                """,
                ("closed" if closed else "scrape_failed", error[:1000], closed, exhaust_attempts_to, job_id),
            )
            self._event(cur, job_id, "scrape", "closed" if closed else "scrape_failed", {"error": error[:500]})

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._tx() as cur:
            cur.execute("SELECT * FROM jobs WHERE id = %s", (job_id,))
            return cur.fetchone()

    # ============================================================ evaluation stage
    def begin_evaluation(self, job_id: str, content_hash: str, *, lease_seconds: int,
                         force: bool = False) -> EvalGate:
        with self._tx() as cur:
            cur.execute(
                """
                UPDATE jobs SET status = 'evaluating', evaluation_attempts = evaluation_attempts + 1,
                       evaluation_lease_until = now() + make_interval(secs => %s), updated_at = now()
                WHERE id = %s AND content_hash = %s
                  AND (status IN ('scraped','evaluation_queued','evaluation_failed')
                       OR (status = 'evaluating' AND evaluation_lease_until < now())
                       OR (%s AND status IN ('evaluated','closed')))
                RETURNING evaluation_attempts
                """,
                (lease_seconds, job_id, content_hash, force),
            )
            row = cur.fetchone()
            if row:
                return EvalGate(EvalAction.EVALUATE, row["evaluation_attempts"], "evaluating")
            cur.execute("SELECT status, content_hash, evaluation_attempts FROM jobs WHERE id = %s", (job_id,))
            cur_row = cur.fetchone()
            if not cur_row:
                return EvalGate(EvalAction.MISSING)
            if cur_row["content_hash"] != content_hash:
                return EvalGate(EvalAction.SKIP_STALE, cur_row["evaluation_attempts"], cur_row["status"])
            if cur_row["status"] == "evaluating":
                return EvalGate(EvalAction.BUSY, cur_row["evaluation_attempts"], cur_row["status"])
            return EvalGate(EvalAction.SKIP_DONE, cur_row["evaluation_attempts"], cur_row["status"])

    def find_reusable_evaluation(self, *, content_hash: str, profile_hash: str, prompt_version: str,
                                 model: str) -> tuple[str, dict[str, Any]] | None:
        """Identical posting text already evaluated (for this profile/prompt/model) under this or
        another URL? Reuse it and save a Gemini call."""
        with self._tx() as cur:
            cur.execute(
                """
                SELECT job_id, full_evaluation FROM evaluations
                WHERE content_hash = %s AND profile_hash = %s AND prompt_version = %s AND model = %s
                ORDER BY evaluated_at ASC LIMIT 1
                """,
                (content_hash, profile_hash, prompt_version, model),
            )
            row = cur.fetchone()
            return (row["job_id"], row["full_evaluation"]) if row else None

    def save_evaluation(self, ev: FinalEvaluation, *, dedupe_key: str | None, provider: str,
                        wants_notification: bool, notification_block_reason: str | None = None
                        ) -> SaveResult:
        """Persist the evaluation + job update + (maybe) notification outbox row, atomically.

        Idempotent: re-running with the same (job, content, profile, prompt, model) returns the
        existing evaluation id and never inserts a second notification (UNIQUE(job_id)).
        """
        llm = ev.llm
        with self._tx() as cur:
            if dedupe_key:
                # Serialise concurrent evaluations of the same posting so exactly one notifies.
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (dedupe_key,))
            cur.execute(
                """
                INSERT INTO evaluations (job_id, content_hash, profile_hash, prompt_version, model,
                    match, match_score, confidence, decision, priority, visa_result, salary_result,
                    skills_match, experience_match, red_flags, positive_signals, reason, attempts,
                    reused_from_job_id, full_evaluation, evaluated_at)
                VALUES (%(job)s, %(ch)s, %(ph)s, %(pv)s, %(model)s, %(match)s, %(score)s, %(conf)s,
                    %(decision)s, %(priority)s, %(visa)s, %(salary)s, %(skills)s, %(exp)s, %(rf)s,
                    %(ps)s, %(reason)s, %(attempts)s, %(reused)s, %(full)s, %(at)s)
                ON CONFLICT ON CONSTRAINT evaluations_idem DO NOTHING
                RETURNING id
                """,
                {
                    "job": ev.job_id, "ch": ev.content_hash, "ph": ev.profile_hash, "pv": ev.prompt_version,
                    "model": ev.model, "match": ev.match, "score": ev.match_score, "conf": ev.confidence,
                    "decision": ev.decision.value, "priority": ev.priority.value,
                    "visa": scoring.visa_result(ev), "salary": scoring.salary_result(ev),
                    "skills": llm.fit.skills_score, "exp": llm.fit.experience_score,
                    "rf": Jsonb([f.model_dump(mode="json") for f in llm.red_flags]),
                    "ps": Jsonb([p.model_dump(mode="json") for p in llm.positive_signals]),
                    "reason": llm.recommendation.reason, "attempts": ev.attempts,
                    "reused": ev.reused_from_job_id, "full": Jsonb(ev.to_dict()), "at": ev.evaluated_at,
                },
            )
            row = cur.fetchone()
            inserted = row is not None
            if row is None:
                cur.execute(
                    "SELECT id FROM evaluations WHERE job_id=%s AND content_hash=%s AND profile_hash=%s "
                    "AND prompt_version=%s AND model=%s",
                    (ev.job_id, ev.content_hash, ev.profile_hash, ev.prompt_version, ev.model),
                )
                row = cur.fetchone()
            evaluation_id = row["id"]

            similar: str | None = None
            sibling_notified = False
            if dedupe_key:
                cur.execute(
                    """
                    SELECT j.id, EXISTS (SELECT 1 FROM notifications n WHERE n.job_id = j.id) AS notified
                    FROM jobs j WHERE j.dedupe_key = %s AND j.id <> %s AND j.status = 'evaluated'
                    ORDER BY j.evaluated_at ASC NULLS LAST LIMIT 1
                    """,
                    (dedupe_key, ev.job_id),
                )
                sib = cur.fetchone()
                if sib:
                    similar, sibling_notified = sib["id"], sib["notified"]

            cur.execute(
                """
                UPDATE jobs SET status = 'evaluated', decision = %s, match_score = %s,
                       current_evaluation_id = %s, company = COALESCE(%s, company),
                       title = COALESCE(NULLIF(%s, ''), title), location = %s, work_mode = %s,
                       dedupe_key = %s, duplicate_of = %s, evaluated_at = %s,
                       evaluation_lease_until = NULL, last_error = NULL, updated_at = now()
                WHERE id = %s
                """,
                (ev.decision.value, ev.match_score, evaluation_id, llm.company.name or llm.job.company,
                 llm.job.title, llm.job.location, llm.job.work_mode.value, dedupe_key, similar,
                 ev.evaluated_at, ev.job_id),
            )

            notification_id: int | None = None
            reason = notification_block_reason or "below_threshold"
            if wants_notification and not notification_block_reason:
                if sibling_notified:
                    reason = "duplicate_posting"
                else:
                    cur.execute(
                        """
                        INSERT INTO notifications (job_id, evaluation_id, provider) VALUES (%s, %s, %s)
                        ON CONFLICT (job_id) DO NOTHING RETURNING id
                        """,
                        (ev.job_id, evaluation_id, provider),
                    )
                    n = cur.fetchone()
                    if n:
                        notification_id, reason = n["id"], "queued"
                    else:
                        cur.execute("SELECT id FROM notifications WHERE job_id = %s", (ev.job_id,))
                        existing = cur.fetchone()
                        notification_id, reason = (existing["id"] if existing else None), "already_exists"

            self._event(cur, ev.job_id, "evaluate", "evaluated", {
                "score": ev.match_score, "decision": ev.decision.value, "confidence": ev.confidence,
                "attempts": ev.attempts, "inserted": inserted, "notification": reason,
                "similar_to": similar, "adjustments": ev.scoring.adjustments,
            })
            return SaveResult(evaluation_id, inserted, notification_id, reason, similar)

    def save_evaluation_failure(self, job_id: str, error: str, *, delivery_count: int,
                                final: bool) -> None:
        with self._tx() as cur:
            cur.execute(
                """UPDATE jobs SET status = 'evaluation_failed', last_error = %s, last_error_at = now(),
                          evaluation_lease_until = NULL, updated_at = now() WHERE id = %s""",
                (error[:1000], job_id),
            )
            self._event(cur, job_id, "evaluate", "evaluation_failed",
                        {"error": error[:500], "delivery_count": delivery_count, "will_dead_letter": final})

    # ============================================================ notifications
    def claim_notification(self, notification_id: int, *, lease_seconds: int,
                           max_attempts: int) -> NotificationClaim | None:
        with self._tx() as cur:
            cur.execute(
                """
                UPDATE notifications SET status = 'sending', attempts = attempts + 1,
                       lease_until = now() + make_interval(secs => %s), updated_at = now()
                WHERE id = %s AND attempts < %s
                  AND (status IN ('pending','failed') OR (status = 'sending' AND lease_until < now()))
                RETURNING id, job_id, evaluation_id, attempts, provider
                """,
                (lease_seconds, notification_id, max_attempts),
            )
            r = cur.fetchone()
            return NotificationClaim(r["id"], r["job_id"], r["evaluation_id"], r["attempts"], r["provider"]) if r else None

    def get_notification_payload(self, job_id: str, evaluation_id: int) -> dict[str, Any] | None:
        with self._tx() as cur:
            cur.execute(
                """SELECT j.id AS job_id, j.url, j.title, j.company, j.location, j.work_mode,
                          e.match_score, e.decision, e.reason, e.salary_result, e.visa_result,
                          e.full_evaluation
                   FROM jobs j JOIN evaluations e ON e.id = %s AND e.job_id = j.id WHERE j.id = %s""",
                (evaluation_id, job_id),
            )
            return cur.fetchone()

    def mark_notification_sent(self, notification_id: int, provider_message_id: str | None) -> None:
        with self._tx() as cur:
            cur.execute(
                """UPDATE notifications SET status = 'sent', sent_at = now(), lease_until = NULL,
                          provider_message_id = %s, last_error = NULL, updated_at = now() WHERE id = %s
                   RETURNING job_id""",
                (provider_message_id, notification_id),
            )
            r = cur.fetchone()
            if r:
                self._event(cur, r["job_id"], "notify", "notification_sent", {"provider_message_id": provider_message_id})

    def mark_notification_failed(self, notification_id: int, error: str) -> None:
        with self._tx() as cur:
            cur.execute(
                """UPDATE notifications SET status = 'failed', lease_until = NULL, last_error = %s,
                          updated_at = now() WHERE id = %s RETURNING job_id, attempts""",
                (error[:1000], notification_id),
            )
            r = cur.fetchone()
            if r:
                self._event(cur, r["job_id"], "notify", "notification_failed",
                            {"error": error[:500], "attempts": r["attempts"]})

    def notifications_needing_dispatch(self, *, older_than_seconds: int, max_attempts: int,
                                       limit: int = 50) -> list[dict[str, Any]]:
        with self._tx() as cur:
            cur.execute(
                """
                SELECT id AS notification_id, job_id, evaluation_id FROM notifications
                WHERE attempts < %s AND updated_at < now() - make_interval(secs => %s)
                  AND (status IN ('pending','failed') OR (status = 'sending' AND lease_until < now()))
                ORDER BY created_at LIMIT %s
                """,
                (max_attempts, older_than_seconds, limit),
            )
            return list(cur.fetchall())

    # ============================================================ maintenance
    def claim_jobs_for_requeue(self, *, stale_minutes: int, max_scrape_attempts: int,
                               limit: int = 100) -> list[dict[str, Any]]:
        """Jobs whose ingest message was probably lost. Resets them to 'new' (or leaves
        'scraped' for hand-off resume) and returns them so the caller can re-enqueue."""
        with self._tx() as cur:
            cur.execute(
                """
                WITH stale AS (
                    SELECT id FROM jobs
                    WHERE scrape_attempts < %(max)s AND (
                          (status = 'new'      AND updated_at < now() - make_interval(mins => %(m)s))
                       OR (status = 'queued'   AND queued_at  < now() - make_interval(mins => %(m)s))
                       OR (status = 'scraping' AND scrape_lease_until < now() - make_interval(mins => %(m)s))
                       OR (status = 'scraped'  AND updated_at < now() - make_interval(mins => %(m)s)))
                    ORDER BY updated_at LIMIT %(lim)s FOR UPDATE SKIP LOCKED
                )
                UPDATE jobs j SET status = CASE WHEN j.status = 'scraped' THEN 'scraped' ELSE 'new' END,
                       updated_at = now()
                FROM stale WHERE j.id = stale.id
                RETURNING j.id, j.url, j.normalized_url, j.url_domain, j.search_query, j.search_location,
                          j.source, j.title, j.discovered_at, j.status
                """,
                {"max": max_scrape_attempts, "m": stale_minutes, "lim": limit},
            )
            return list(cur.fetchall())

    def expire_old_jobs(self, days: int) -> int:
        if days <= 0:
            return 0
        with self._tx() as cur:
            cur.execute(
                """UPDATE jobs SET status = 'expired', updated_at = now()
                   WHERE status IN ('evaluated','scrape_failed','evaluation_failed')
                     AND COALESCE(scraped_at, discovered_at) < now() - make_interval(days => %s)""",
                (days,),
            )
            return cur.rowcount

    def status_counts(self) -> dict[str, int]:
        with self._tx() as cur:
            cur.execute("SELECT status, count(*) AS n FROM jobs GROUP BY status")
            return {r["status"]: r["n"] for r in cur.fetchall()}

    def ping(self) -> bool:
        with self._tx() as cur:
            cur.execute("SELECT 1 AS ok")
            return cur.fetchone()["ok"] == 1

    # ============================================================ API budgets
    _PERIOD_START = {
        "day": "(now() AT TIME ZONE 'utc')::date",
        "week": "date_trunc('week', now() AT TIME ZONE 'utc')::date",
        "month": "date_trunc('month', now() AT TIME ZONE 'utc')::date",
    }
    _PERIOD_ORDER = ("day", "week", "month")  # fixed lock order => no deadlocks between workers

    def reserve_budget(self, provider: str, n: int, limits: dict[str, int]) -> tuple[bool, str | None, dict[str, int]]:
        """Atomically add ``n`` calls to every limited period, or add nothing.

        Returns ``(ok, blocking_period, used_by_period)``. Rows are locked ``FOR UPDATE`` so
        concurrent workers serialise per provider/period and can never overshoot a limit.
        """
        active = {p: limits[p] for p in self._PERIOD_ORDER if limits.get(p, 0) > 0}
        if not active:
            return True, None, {}
        used: dict[str, int] = {}
        with self._tx() as cur:
            for p in active:
                cur.execute(
                    f"INSERT INTO api_usage (provider, period, period_start) "
                    f"VALUES (%s, %s, {self._PERIOD_START[p]}) ON CONFLICT DO NOTHING", (provider, p))
            for p in active:
                cur.execute(
                    f"SELECT calls FROM api_usage WHERE provider = %s AND period = %s "
                    f"AND period_start = {self._PERIOD_START[p]} FOR UPDATE", (provider, p))
                used[p] = cur.fetchone()["calls"]
            for p, lim in active.items():
                if used[p] + n > lim:
                    return False, p, used
            for p in active:
                cur.execute(
                    f"UPDATE api_usage SET calls = calls + %s, updated_at = now() WHERE provider = %s "
                    f"AND period = %s AND period_start = {self._PERIOD_START[p]}", (n, provider, p))
        return True, None, used

    def budget_remaining(self, provider: str, limits: dict[str, int]) -> int | None:
        active = {p: limits[p] for p in self._PERIOD_ORDER if limits.get(p, 0) > 0}
        if not active:
            return None
        remaining: list[int] = []
        with self._tx() as cur:
            for p, lim in active.items():
                cur.execute(
                    f"SELECT calls FROM api_usage WHERE provider = %s AND period = %s "
                    f"AND period_start = {self._PERIOD_START[p]}", (provider, p))
                row = cur.fetchone()
                remaining.append(lim - (row["calls"] if row else 0))
        return max(0, min(remaining))

    def usage_snapshot(self) -> list[dict[str, Any]]:
        with self._tx() as cur:
            cur.execute(
                f"""SELECT provider, period, period_start, calls FROM api_usage
                    WHERE (period = 'day'   AND period_start = {self._PERIOD_START['day']})
                       OR (period = 'week'  AND period_start = {self._PERIOD_START['week']})
                       OR (period = 'month' AND period_start = {self._PERIOD_START['month']})
                    ORDER BY provider, period""")
            return list(cur.fetchall())

    def count_pending_scrapes(self) -> int:
        """Jobs that will (or may) still cost a Firecrawl call: waiting in / being processed by the scraper."""
        with self._tx() as cur:
            cur.execute("SELECT count(*) AS n FROM jobs WHERE status IN ('new','queued','scraping')")
            return cur.fetchone()["n"]

    def release_scrape(self, job_id: str) -> None:
        """Give a job back (budget spent mid-flight): no attempt consumed, maintenance re-queues it later."""
        with self._tx() as cur:
            cur.execute(
                """UPDATE jobs SET status = 'queued', queued_at = now(), updated_at = now(),
                          scrape_attempts = GREATEST(scrape_attempts - 1, 0), scrape_lease_until = NULL
                   WHERE id = %s AND status = 'scraping'""", (job_id,))
            self._event(cur, job_id, "scrape", "deferred_budget", {})

    # ============================================================ events
    def record_event(self, job_id: str, stage: str, event: str, detail: dict[str, Any] | None = None) -> None:
        """Best-effort audit event (never raises)."""
        try:
            with self._tx() as cur:
                self._event(cur, job_id, stage, event, detail or {})
        except Exception:  # noqa: BLE001 - audit trail must never break the pipeline
            pass

    @staticmethod
    def _event(cur: psycopg.Cursor, job_id: str, stage: str, event: str, detail: dict[str, Any]) -> None:
        cur.execute(
            "INSERT INTO job_events (job_id, stage, event, detail) "
            "SELECT %s, %s, %s, %s WHERE EXISTS (SELECT 1 FROM jobs WHERE id = %s)",  # unknown job => no-op, no FK error
            (job_id, stage, event, Jsonb(json.loads(json.dumps(detail, default=str))), job_id),
        )


_db: Database | None = None


def get_database(settings: Settings) -> Database:
    global _db
    if _db is None:
        _db = Database(settings)
    return _db

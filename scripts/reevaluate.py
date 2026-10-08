"""Re-run evaluation for stored jobs WITHOUT re-scraping (e.g. after editing profile.json).

    python scripts/reevaluate.py --min-score 40 --limit 200 [--decision maybe] [--dry-run]

Builds scraped-job messages from the raw content kept in PostgreSQL and publishes them to
Service Bus with reevaluate=true. A changed profile/prompt/model produces a new evaluation row
(unique key = job + content + profile + prompt + model); notifications stay one-per-job.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.config import Settings  # noqa: E402
from services.database import Database  # noqa: E402
from services.pipeline import _scraped_message_from_job  # noqa: E402
from services.queues import ScrapedJobPublisher  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-score", type=int, default=0)
    ap.add_argument("--decision", action="append", help="limit to these decisions (repeatable)")
    ap.add_argument("--limit", type=int, default=100)
    ap.add_argument("--dry-run", action="store_true")
    a = ap.parse_args()

    s = Settings.from_env(os.environ)
    db = Database(s)
    with db._tx() as cur:
        cur.execute(
            """SELECT * FROM jobs WHERE description IS NOT NULL AND content_hash IS NOT NULL
               AND status IN ('evaluated','evaluation_failed')
               AND COALESCE(match_score, 0) >= %s AND (%s::text[] IS NULL OR decision = ANY(%s))
               ORDER BY evaluated_at DESC NULLS LAST LIMIT %s""",
            (a.min_score, a.decision, a.decision, a.limit))
        jobs = cur.fetchall()
    print(f"{len(jobs)} jobs selected")
    if a.dry_run:
        return 0
    pub = ScrapedJobPublisher(s)
    for j in jobs:
        pub.publish(_scraped_message_from_job(s, j, attempt=j["scrape_attempts"] or 1, reevaluate=True))
    print("published", len(jobs))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

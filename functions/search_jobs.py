"""Function A - timer-triggered job search (Brave -> Storage Queue)."""

import logging
import os

import azure.functions as func

from services.container import get_container
from services.pipeline import run_search

bp = func.Blueprint()

# Schedule is configurable without code changes: SEARCH_SCHEDULE (NCRONTAB, 6 fields).
@bp.timer_trigger(schedule="%SEARCH_SCHEDULE%", arg_name="timer", run_on_startup=False, use_monitor=True)
def search_jobs(timer: func.TimerRequest) -> None:
    c = get_container()
    if os.environ.get("SEARCH_ENABLED", "true").lower() in ("false", "0", "no"):
        logging.info("search disabled via SEARCH_ENABLED")
        return
    if timer.past_due:
        logging.warning("search timer is past due; running now")
    c.settings.require("brave_api_key")
    run_search(settings=c.settings, db=c.db, config=c.config, brave=c.brave, ingest=c.ingest_queue,
               firecrawl_budget=c.firecrawl_budget)

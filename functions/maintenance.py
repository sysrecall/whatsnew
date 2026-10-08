"""Function E - periodic safety net: re-enqueue lost work, re-dispatch notifications, expire old jobs."""

import azure.functions as func

from services.container import get_container
from services.pipeline import run_maintenance

bp = func.Blueprint()


@bp.timer_trigger(schedule="%MAINTENANCE_SCHEDULE%", arg_name="timer", run_on_startup=False, use_monitor=True)
def maintenance(timer: func.TimerRequest) -> None:
    c = get_container()
    run_maintenance(settings=c.settings, db=c.db, ingest=c.ingest_queue, notif_queue=c.notification_queue,
                    firecrawl_budget=c.firecrawl_budget)

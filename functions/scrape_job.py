"""Function B - Storage Queue trigger: scrape one job page with Firecrawl -> Service Bus."""

import os

import azure.functions as func

from services.container import get_container
from services.pipeline import run_scrape

bp = func.Blueprint()


@bp.queue_trigger(arg_name="msg", queue_name="%INGEST_QUEUE_NAME%", connection="AzureWebJobsStorage")
def scrape_job(msg: func.QueueMessage) -> None:
    c = get_container()
    run_scrape(
        settings=c.settings, db=c.db, firecrawl=c.firecrawl, publisher=c.publisher,
        raw_message=msg.get_body().decode("utf-8"),
        dequeue_count=msg.dequeue_count or 1, firecrawl_budget=c.firecrawl_budget,
        max_dequeue_count=int(os.environ.get("QUEUE_MAX_DEQUEUE_COUNT", "5")),
    )

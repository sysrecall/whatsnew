"""Function C - Service Bus trigger: evaluate one scraped job with Gemini.

Settlement: returning normally completes the message; raising abandons it, Service Bus
redelivers (``delivery_count`` grows) and after the queue's ``maxDeliveryCount`` it moves
to the dead-letter queue with the exception recorded. The job's failure reason is also
written to ``jobs.last_error`` / ``job_events`` on every failed delivery, so a failed job
never just vanishes.
"""

import os

import azure.functions as func

from services.container import get_container
from services.pipeline import run_evaluate

bp = func.Blueprint()


@bp.service_bus_queue_trigger(arg_name="msg", queue_name="%SERVICE_BUS_QUEUE_NAME%",
                              connection="ServiceBusConnection")
def evaluate_job(msg: func.ServiceBusMessage) -> None:
    c = get_container()
    run_evaluate(
        settings=c.settings, db=c.db, config=c.config, evaluator=c.evaluator,
        notif_queue=c.notification_queue, raw_message=msg.get_body().decode("utf-8"),
        delivery_count=msg.delivery_count or 1,
        max_delivery_count=int(os.environ.get("SERVICE_BUS_MAX_DELIVERY_COUNT", "5")),
    )

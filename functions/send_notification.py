"""Function D - Storage Queue trigger: deliver one phone notification (decoupled from evaluation)."""

import azure.functions as func

from services.container import get_container
from services.pipeline import run_notify

bp = func.Blueprint()


@bp.queue_trigger(arg_name="msg", queue_name="%NOTIFICATION_QUEUE_NAME%", connection="AzureWebJobsStorage")
def send_notification(msg: func.QueueMessage) -> None:
    c = get_container()
    # run_notify never raises for provider failures: the outbox row + sweeper own retries.
    run_notify(settings=c.settings, db=c.db, notifier=c.notifier, raw_message=msg.get_body().decode("utf-8"))

import base64
import json

from models.job import DiscoveredJobMessage, ScrapedJobMessage
from services.queues import ScrapedJobPublisher, StorageQueueSender
from tests.conftest import make_settings


class FakeQueueClient:
    def __init__(self):
        self.sent = []

    def send_message(self, body):
        self.sent.append(body)


def test_storage_queue_sender_sends_json_body():
    qc = FakeQueueClient()
    m = DiscoveredJobMessage(job_id="j", url="https://a.com/1", normalized_url="https://a.com/1", search_query="q")
    StorageQueueSender(make_settings(), "job-urls", client=qc).send_discovered(m)
    assert json.loads(qc.sent[0])["job_id"] == "j"


def test_service_bus_message_has_dedup_and_correlation_ids():
    pub = ScrapedJobPublisher(make_settings(), client=object())
    m = ScrapedJobMessage(job_id="a" * 32, url="u", normalized_url="n", content="c", content_hash="f" * 64, source="a.com")
    sb = pub.build(m)
    assert sb.message_id == f"{'a' * 32}:{'f' * 16}" and sb.correlation_id == "a" * 32
    assert sb.application_properties["job_id"] == "a" * 32
    assert pub.build(m.model_copy(update={"reevaluate": True})).message_id.endswith(":reeval")


def test_function_app_registers_all_five_functions():
    import function_app

    funcs = function_app.app.get_functions()  # call once: the SDK builds the list on first call
    triggers = {f.get_function_name(): f.get_trigger().type for f in funcs}
    assert triggers == {"search_jobs": "timerTrigger", "scrape_job": "queueTrigger",
                        "evaluate_job": "serviceBusTrigger", "send_notification": "queueTrigger",
                        "maintenance": "timerTrigger"}

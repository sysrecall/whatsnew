"""Inspect or replay the Service Bus dead-letter queue.

    python scripts/dlq_replay.py            # list dead-lettered messages (peek, non-destructive)
    python scripts/dlq_replay.py --replay   # resubmit them to the main queue, then complete them

Why a message was dead-lettered is also in PostgreSQL: SELECT last_error FROM jobs WHERE id = '<job_id>'
and SELECT * FROM job_events WHERE job_id = '<job_id>' ORDER BY created_at.
"""
import argparse
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from azure.servicebus import ServiceBusClient, ServiceBusMessage, ServiceBusSubQueue  # noqa: E402

from core.config import Settings  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--replay", action="store_true")
    ap.add_argument("--max", type=int, default=100)
    a = ap.parse_args()
    s = Settings.from_env(os.environ)
    if s.service_bus_connection_string:
        client = ServiceBusClient.from_connection_string(s.service_bus_connection_string)
    else:
        from azure.identity import DefaultAzureCredential
        client = ServiceBusClient(s.service_bus_namespace, credential=DefaultAzureCredential())
    with client:
        recv = client.get_queue_receiver(s.service_bus_queue_name, sub_queue=ServiceBusSubQueue.DEAD_LETTER,
                                         max_wait_time=5)
        with recv:
            if not a.replay:
                for m in recv.peek_messages(max_message_count=a.max):
                    print(m.message_id, m.correlation_id, m.dead_letter_reason, "|", m.dead_letter_error_description)
                return 0
            with client.get_queue_sender(s.service_bus_queue_name) as sender:
                n = 0
                for m in recv.receive_messages(max_message_count=a.max, max_wait_time=5):
                    sender.send_messages(ServiceBusMessage(str(m), content_type="application/json",
                                                           correlation_id=m.correlation_id,
                                                           message_id=f"{m.message_id}:replay{n}"))
                    recv.complete_message(m)
                    n += 1
                print("replayed", n)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

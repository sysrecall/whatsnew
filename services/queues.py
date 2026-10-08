"""Azure Storage Queue + Service Bus senders.

Connection strategy: a connection string if provided (local dev / Azurite / emulator),
otherwise **managed identity** via ``DefaultAzureCredential`` (production; no secrets).
"""

from __future__ import annotations

from typing import Any

from azure.core.exceptions import ResourceExistsError
from azure.servicebus import ServiceBusClient, ServiceBusMessage
from azure.storage.queue import QueueClient, TextBase64EncodePolicy, TextBase64DecodePolicy

from core.config import Settings
from core.errors import ConfigError, TransientError
from models.job import DiscoveredJobMessage, NotificationMessage, ScrapedJobMessage


def _credential():
    from azure.identity import DefaultAzureCredential

    return DefaultAzureCredential()


class StorageQueueSender:
    """Sends JSON messages base64-encoded, matching the Functions queue trigger default."""

    def __init__(self, settings: Settings, queue_name: str, client: Any | None = None):
        self._s, self.queue_name = settings, queue_name
        if client is not None:
            self._client = client
            return
        kwargs = {"message_encode_policy": TextBase64EncodePolicy(), "message_decode_policy": TextBase64DecodePolicy()}
        if settings.storage_connection_string:
            self._client = QueueClient.from_connection_string(settings.storage_connection_string, queue_name, **kwargs)
        elif settings.storage_account_name:
            self._client = QueueClient(
                f"https://{settings.storage_account_name}.queue.core.windows.net", queue_name,
                credential=_credential(), **kwargs)
        else:
            raise ConfigError("set AZURE_STORAGE_CONNECTION_STRING or STORAGE_ACCOUNT_NAME")
        if settings.auto_create_queues:
            try:
                self._client.create_queue()
            except ResourceExistsError:
                pass

    def send_json(self, body: str) -> None:
        try:
            self._client.send_message(body)
        except Exception as exc:  # network/auth/throttle: all retryable from our side
            raise TransientError(f"storage queue send failed: {exc}") from exc

    def send_discovered(self, msg: DiscoveredJobMessage) -> None:
        self.send_json(msg.to_json())

    def send_notification(self, msg: NotificationMessage) -> None:
        self.send_json(msg.to_json())


class ScrapedJobPublisher:
    """Publishes scraped jobs to the Service Bus queue."""

    def __init__(self, settings: Settings, client: ServiceBusClient | None = None):
        self._s = settings
        if client is not None:
            self._client = client
        elif settings.service_bus_connection_string:
            self._client = ServiceBusClient.from_connection_string(settings.service_bus_connection_string)
        elif settings.service_bus_namespace:
            self._client = ServiceBusClient(settings.service_bus_namespace, credential=_credential())
        else:
            raise ConfigError("set SERVICE_BUS_CONNECTION_STRING or SERVICE_BUS_NAMESPACE")

    def build(self, msg: ScrapedJobMessage) -> ServiceBusMessage:
        sb = ServiceBusMessage(
            msg.to_json(),
            content_type="application/json",
            subject="scraped-job",
            # message_id + correlation_id: stable per (job, content), so Service Bus duplicate
            # detection (Standard tier) collapses re-sends, and logs correlate on job_id.
            message_id=f"{msg.job_id}:{msg.content_hash[:16]}" + (":reeval" if msg.reevaluate else ""),
            correlation_id=msg.job_id,
            application_properties={"job_id": msg.job_id, "source": msg.source, "schema_version": msg.schema_version},
        )
        return sb

    def publish(self, msg: ScrapedJobMessage) -> None:
        try:
            with self._client.get_queue_sender(self._s.service_bus_queue_name) as sender:
                sender.send_messages(self.build(msg))
        except Exception as exc:
            raise TransientError(f"service bus publish failed: {exc}") from exc

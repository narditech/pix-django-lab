"""
Outbox transports (the publisher abstraction).

The demo runs with a local fake transport; production flips one env var
(OUTBOX_TRANSPORT=azure_service_bus + AZURE_SERVICEBUS_CONNECTION_STRING,
sourced from Key Vault / managed identity) and the same drain code publishes
to Azure Service Bus. The Azure SDK is imported lazily so the lab and its
tests never need Azure credentials -- or even the package's runtime paths.
"""

import json
import logging
from typing import Protocol

from django.conf import settings

from .models import OutboxEvent

logger = logging.getLogger(__name__)


class Transport(Protocol):
    def publish(self, event: OutboxEvent) -> None:
        """Deliver one event, or raise. Returning means 'broker accepted it'."""
        ...


class InMemoryTransport:
    """Fake transport for tests and local inspection."""

    def __init__(self) -> None:
        self.published: list[OutboxEvent] = []

    def publish(self, event: OutboxEvent) -> None:
        self.published.append(event)


class ConsoleTransport:
    """Local demo transport: 'publishing' means logging the event as JSON."""

    def publish(self, event: OutboxEvent) -> None:
        logger.info("outbox publish %s", json.dumps(event.payload, sort_keys=True))
        print(f"[outbox] {event.event_type} id={event.id} payload={json.dumps(event.payload, sort_keys=True)}", flush=True)


class AzureServiceBusTransport:
    """Azure Service Bus queue publisher (production path).

    `message_id` is the outbox event id, so Service Bus duplicate detection
    (enabled on the queue in infra/) and downstream consumers can both
    deduplicate the at-least-once redeliveries the outbox pattern allows.
    """

    def __init__(self, connection_string: str, queue_name: str) -> None:
        if not connection_string:
            raise ValueError(
                "AZURE_SERVICEBUS_CONNECTION_STRING is required when "
                "OUTBOX_TRANSPORT=azure_service_bus"
            )
        self._connection_string = connection_string
        self._queue_name = queue_name
        self._client = None
        self._sender = None

    def _ensure_sender(self):
        if self._sender is None:
            from azure.servicebus import ServiceBusClient  # lazy: demo-safe

            self._client = ServiceBusClient.from_connection_string(
                self._connection_string
            )
            self._sender = self._client.get_queue_sender(queue_name=self._queue_name)
        return self._sender

    def publish(self, event: OutboxEvent) -> None:
        from azure.servicebus import ServiceBusMessage  # lazy: demo-safe

        message = ServiceBusMessage(
            body=json.dumps(event.payload, sort_keys=True),
            content_type="application/json",
            message_id=str(event.id),
            subject=event.event_type,
            application_properties={
                "event_type": event.event_type,
                "aggregate_id": str(event.aggregate_id),
            },
        )
        self._ensure_sender().send_messages(message)

    def close(self) -> None:
        if self._sender is not None:
            self._sender.close()
        if self._client is not None:
            self._client.close()
        self._sender = self._client = None


def get_transport(name: str | None = None) -> Transport:
    chosen = (name or settings.OUTBOX_TRANSPORT or "console").strip().lower()
    if chosen in ("console", "fake", "local"):
        return ConsoleTransport()
    if chosen == "memory":
        return InMemoryTransport()
    if chosen in ("azure_service_bus", "service_bus", "azure"):
        return AzureServiceBusTransport(
            connection_string=settings.AZURE_SERVICEBUS_CONNECTION_STRING,
            queue_name=settings.AZURE_SERVICEBUS_QUEUE_NAME,
        )
    raise ValueError(f"Unknown OUTBOX_TRANSPORT: {chosen!r}")

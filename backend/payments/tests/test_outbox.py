import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from django.db import connection
from django.test import override_settings

from payments.models import OutboxEvent
from payments.outbox import drain_outbox
from payments.publishers import (
    AzureServiceBusTransport,
    ConsoleTransport,
    InMemoryTransport,
    OCIQueueTransport,
    get_transport,
)

from .conftest import post_payment

pytestmark = pytest.mark.django_db


def test_outbox_written_atomically_with_payment(api, accounts, new_key):
    assert OutboxEvent.objects.count() == 0
    post_payment(api, new_key)
    event = OutboxEvent.objects.get()
    assert event.published_at is None
    assert event.attempts == 0


def test_publisher_drains_outbox(api, accounts, new_key):
    post_payment(api, new_key)
    transport = InMemoryTransport()

    stats = drain_outbox(transport)
    assert stats == {"published": 1, "failed": 0, "examined": 1}
    assert len(transport.published) == 1
    assert transport.published[0].payload["amount"] == "12.34"

    event = OutboxEvent.objects.get()
    assert event.published_at is not None
    assert event.attempts == 1
    assert event.claimed_at is None

    # Second pass: nothing left -- published events are not resent by us.
    # (At-least-once duplicates can still occur on crash; consumers dedup.)
    assert drain_outbox(transport) == {"published": 0, "failed": 0, "examined": 0}
    assert len(transport.published) == 1


class FailingTransport:
    def publish(self, event):
        raise RuntimeError("broker unavailable")


def test_failed_publish_stays_pending_with_attempt_recorded(api, accounts, new_key):
    post_payment(api, new_key)

    stats = drain_outbox(FailingTransport())
    assert stats == {"published": 0, "failed": 1, "examined": 1}

    event = OutboxEvent.objects.get()
    assert event.published_at is None
    assert event.attempts == 1
    assert "broker unavailable" in event.last_error
    assert event.claimed_at is None  # lease released for the next pass

    # Broker recovers: the same event now goes out.
    transport = InMemoryTransport()
    assert drain_outbox(transport)["published"] == 1
    assert OutboxEvent.objects.get().published_at is not None


def test_transport_selection_is_env_driven():
    assert isinstance(get_transport("console"), ConsoleTransport)
    assert isinstance(get_transport("memory"), InMemoryTransport)
    with pytest.raises(ValueError):
        get_transport("carrier-pigeon")


@override_settings(
    OUTBOX_TRANSPORT="azure_service_bus", AZURE_SERVICEBUS_CONNECTION_STRING=""
)
def test_azure_transport_requires_connection_string():
    with pytest.raises(ValueError, match="AZURE_SERVICEBUS_CONNECTION_STRING"):
        get_transport()


def test_azure_transport_constructs_without_touching_azure():
    # Lazy SDK import + lazy client: constructing must not need network.
    transport = AzureServiceBusTransport(
        connection_string="Endpoint=sb://example.servicebus.windows.net/;SharedAccessKeyName=x;SharedAccessKey=y",
        queue_name="pix-payment-events",
    )
    assert transport._sender is None


@override_settings(OUTBOX_TRANSPORT="oci_queue", OCI_QUEUE_ID="", OCI_QUEUE_ENDPOINT="")
def test_oci_transport_requires_queue_and_endpoint():
    with pytest.raises(ValueError, match="OCI_QUEUE_ID"):
        get_transport()


class RecordingQueueClient:
    def __init__(self):
        self.calls = []

    def put_messages(self, **kwargs):
        self.calls.append(kwargs)


def test_oci_transport_sends_the_event_id_as_the_deduplication_id(api, accounts, new_key):
    post_payment(api, new_key)
    transport = OCIQueueTransport(queue_id="q", endpoint="https://queue.example")
    assert transport._client is None  # constructing must not need credentials
    transport._client = client = RecordingQueueClient()

    assert drain_outbox(transport)["published"] == 1

    event = OutboxEvent.objects.get()
    (call,) = client.calls
    (message,) = call["put_messages_details"].messages
    assert call["queue_id"] == "q"
    assert json.loads(message.content) == event.payload
    assert message.message_deduplication_id == str(event.id)
    assert message.metadata.channel_id == OCIQueueTransport.CHANNEL
    assert message.metadata.custom_properties["event_id"] == str(event.id)


@pytest.mark.django_db(transaction=True)
def test_parallel_publishers_take_disjoint_batches():
    """Two replicas on one backlog: every event goes out, and only once."""
    for _ in range(40):
        OutboxEvent.objects.create(aggregate_id=uuid4(), event_type="test", payload={})
    transports = [InMemoryTransport(), InMemoryTransport()]

    def drain(transport):
        try:
            for _ in range(40):
                drain_outbox(transport, limit=5)
                if not OutboxEvent.objects.filter(published_at__isnull=True).exists():
                    return
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(drain, transports))

    sent = [event.pk for transport in transports for event in transport.published]
    assert len(sent) == 40
    assert len(set(sent)) == 40

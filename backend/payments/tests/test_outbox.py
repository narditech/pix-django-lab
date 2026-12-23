import pytest
from django.test import override_settings

from payments.models import OutboxEvent
from payments.outbox import drain_outbox
from payments.publishers import (
    AzureServiceBusTransport,
    ConsoleTransport,
    InMemoryTransport,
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

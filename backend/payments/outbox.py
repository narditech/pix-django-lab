"""
Draining the transactional outbox.

Delivery semantics are at-least-once by construction: we publish first and
only then mark the row published. A crash between the two republishes the
event, which is safe because consumers deduplicate on the event id (and
Service Bus duplicate detection uses it as message_id). The alternative
order (mark, then publish) could lose events, which is the one outcome a
payments system must not have.

Claiming: a pass first leases a batch (claimed_at) inside a short
transaction -- SELECT ... FOR UPDATE SKIP LOCKED on PostgreSQL/Azure SQL,
so parallel publisher replicas take disjoint batches -- then publishes
outside any transaction, then marks rows published. Expired leases
(crashed publisher) become claimable again.
"""

from datetime import timedelta

from django.db import connection, models, transaction
from django.utils import timezone

from .models import OutboxEvent
from .publishers import Transport

LEASE = timedelta(seconds=60)


def _claim_batch(limit: int) -> list[OutboxEvent]:
    now = timezone.now()
    with transaction.atomic():
        pending = (
            OutboxEvent.objects.filter(published_at__isnull=True)
            .filter(
                models.Q(claimed_at__isnull=True)
                | models.Q(claimed_at__lt=now - LEASE)
            )
            .order_by("created_at")
        )
        if not connection.features.has_select_for_update_skip_locked:
            events = list(pending[:limit])
        elif connection.features.supports_select_for_update_with_limit:
            events = list(pending.select_for_update(skip_locked=True)[:limit])
        else:
            # Oracle has no row limit together with FOR UPDATE (ORA-02014). Pick
            # the oldest candidates first, then lock those rows. The filters run
            # again under the lock, so a row that another publisher claimed in
            # between drops out and the next pass picks up what is left.
            candidates = list(pending.values_list("pk", flat=True)[:limit])
            events = list(pending.filter(pk__in=candidates).select_for_update(skip_locked=True))
        if events:
            OutboxEvent.objects.filter(pk__in=[e.pk for e in events]).update(
                claimed_at=now
            )
        return events


def drain_outbox(transport: Transport, limit: int = 100) -> dict:
    """Publish up to `limit` pending events, oldest first. Returns stats."""
    events = _claim_batch(limit)
    published = failed = 0
    for event in events:
        try:
            transport.publish(event)
        except Exception as exc:  # keep draining; retry this one next pass
            failed += 1
            OutboxEvent.objects.filter(pk=event.pk).update(
                attempts=event.attempts + 1,
                last_error=str(exc)[:2000],
                claimed_at=None,
            )
            continue
        OutboxEvent.objects.filter(pk=event.pk, published_at__isnull=True).update(
            published_at=timezone.now(),
            attempts=event.attempts + 1,
            last_error="",
            claimed_at=None,
        )
        published += 1
    return {"published": published, "failed": failed, "examined": len(events)}

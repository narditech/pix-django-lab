"""
Money is Decimal end to end -- never float. Amounts cross the API as strings
("12.34") so no binary floating point ever touches a monetary value.
"""

import uuid
from decimal import Decimal

from django.db import models


class Account(models.Model):
    """A demo account with a stored balance.

    Production honesty: a real ledger would not trust a mutable balance
    column as the source of truth; it would append double-entry ledger rows
    and derive (or cache) balances from them. The balance column here keeps
    the demo legible while the transfer itself stays atomic and locked.
    """

    slug = models.SlugField(max_length=64, unique=True)
    name = models.CharField(max_length=120)
    balance = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    currency = models.CharField(max_length=3, default="BRL")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(balance__gte=0),
                name="account_balance_non_negative",
            )
        ]

    def __str__(self) -> str:
        return f"{self.slug}: {self.balance} {self.currency}"


class Payment(models.Model):
    """One committed Pix payment intention.

    `idempotency_key` carries a database UNIQUE constraint -- that constraint,
    not application code, is the final arbiter when two identical requests
    race. `request_fingerprint` lets us distinguish a legitimate retry
    (same key, same payload -> replay) from key reuse with a different
    payload (same key, different payload -> 422).
    """

    class Status(models.TextChoices):
        COMMITTED = "COMMITTED", "Committed"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    idempotency_key = models.CharField(max_length=128, unique=True)
    request_fingerprint = models.CharField(max_length=64)
    payer = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="payments_sent")
    payee = models.ForeignKey(Account, on_delete=models.PROTECT, related_name="payments_received")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, default="BRL")
    description = models.CharField(max_length=280, blank=True, default="")
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.COMMITTED)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(amount__gt=0), name="payment_amount_positive"
            )
        ]
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"{self.payer.slug} -> {self.payee.slug} {self.amount} ({self.status})"


class OutboxEvent(models.Model):
    """Transactional outbox row.

    Written in the SAME database transaction as the debit/credit and the
    Payment row, so an event exists if and only if the payment committed.
    A separate publisher drains unpublished rows to the broker
    (at-least-once: consumers deduplicate on the event id).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    aggregate_type = models.CharField(max_length=64, default="pix_payment")
    aggregate_id = models.UUIDField()
    event_type = models.CharField(max_length=128)
    payload = models.JSONField()
    created_at = models.DateTimeField(auto_now_add=True)
    published_at = models.DateTimeField(null=True, blank=True)
    # Publisher lease: a drain pass claims rows, publishes OUTSIDE any DB
    # transaction (no network I/O while holding locks), then marks them.
    # A crashed publisher's claims expire and the rows are retried.
    claimed_at = models.DateTimeField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    last_error = models.TextField(blank=True, default="")

    class Meta:
        ordering = ["created_at"]
        indexes = [
            models.Index(fields=["published_at", "created_at"], name="outbox_pending_idx")
        ]

    @property
    def is_published(self) -> bool:
        return self.published_at is not None

    def __str__(self) -> str:
        state = "published" if self.is_published else "pending"
        return f"{self.event_type} {self.id} ({state})"

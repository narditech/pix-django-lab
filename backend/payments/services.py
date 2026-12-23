"""
The payment service: the one place money moves.

Idempotency contract
--------------------
* The client generates ONE Idempotency-Key per payment *intention*
  (crypto.randomUUID() in the browser) and reuses it on every retry,
  double-click, or network timeout for that intention.
* Same key + same payload  -> the original payment is replayed
  (HTTP 200, `Idempotent-Replayed: true`), money does not move again.
* Same key + different payload -> 422 `idempotency_key_conflict`.
  The key was already spent on another intention; silently accepting
  either payload would be wrong.
* Concurrency: account rows are locked with select_for_update in a
  deterministic order (by slug) to avoid deadlocks, the existence check
  is repeated *inside* the lock, and the UNIQUE constraint on
  `idempotency_key` is the final arbiter -- an IntegrityError from a
  racing insert is caught outside the atomic block and turned into a
  replay (or a 422), never a 500 and never a double debit.
"""

import hashlib
import json
import time
from decimal import Decimal

from django.db import IntegrityError, OperationalError, transaction

from .models import Account, OutboxEvent, Payment

CENT = Decimal("0.01")
EVENT_TYPE = "pix.payment.committed"


class PaymentError(Exception):
    status_code = 400
    code = "payment_error"

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


class IdempotencyConflict(PaymentError):
    status_code = 422
    code = "idempotency_key_conflict"


class InsufficientFunds(PaymentError):
    status_code = 422
    code = "insufficient_funds"


class InvalidPayment(PaymentError):
    status_code = 400
    code = "invalid_payment"


class AccountNotFound(PaymentError):
    status_code = 404
    code = "account_not_found"


def fingerprint(*, payer: str, payee: str, amount: Decimal, description: str) -> str:
    """Stable hash of the canonical payload an idempotency key was spent on."""
    canonical = json.dumps(
        {
            "payer": payer,
            "payee": payee,
            # Normalize so "12.3" and "12.30" are the same intention.
            "amount": str(amount.quantize(CENT)),
            "description": description.strip(),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _replay_or_conflict(existing: Payment, expected_fingerprint: str) -> Payment:
    if existing.request_fingerprint != expected_fingerprint:
        raise IdempotencyConflict(
            "Idempotency-Key was already used with a different payload. "
            "Generate a new key for a new payment intention."
        )
    return existing


def create_payment(
    *,
    idempotency_key: str,
    payer_slug: str,
    payee_slug: str,
    amount: Decimal,
    description: str = "",
) -> tuple[Payment, bool]:
    """Create (or replay) a payment. Returns (payment, replayed)."""
    if not isinstance(amount, Decimal):
        # Defense in depth: float must never reach the ledger.
        raise InvalidPayment("Amount must be a Decimal (send it as a string, e.g. \"12.34\").")
    if amount <= 0:
        raise InvalidPayment("Amount must be greater than zero.")
    if amount != amount.quantize(CENT):
        raise InvalidPayment("Amount must have at most two decimal places.")
    if payer_slug == payee_slug:
        raise InvalidPayment("Payer and payee must be different accounts.")

    fp = fingerprint(
        payer=payer_slug, payee=payee_slug, amount=amount, description=description
    )

    # Fast path: a plain retry after the original already committed.
    existing = Payment.objects.filter(idempotency_key=idempotency_key).first()
    if existing is not None:
        return _replay_or_conflict(existing, fp), True

    # A couple of retries cover SQLite "database is locked" in tests and
    # serialization/deadlock noise on real databases. Each attempt re-checks
    # idempotency first, so retrying is always safe.
    last_error: Exception | None = None
    for attempt in range(4):
        try:
            return _create_once(
                idempotency_key=idempotency_key,
                payer_slug=payer_slug,
                payee_slug=payee_slug,
                amount=amount,
                description=description.strip(),
                fp=fp,
            )
        except IntegrityError:
            # Lost the insert race on the UNIQUE idempotency_key constraint:
            # the winner's row is now visible; replay it (or 422).
            existing = Payment.objects.filter(idempotency_key=idempotency_key).first()
            if existing is not None:
                return _replay_or_conflict(existing, fp), True
            raise
        except OperationalError as exc:  # locked / deadlock / serialization
            last_error = exc
            existing = Payment.objects.filter(idempotency_key=idempotency_key).first()
            if existing is not None:
                return _replay_or_conflict(existing, fp), True
            time.sleep(0.05 * (attempt + 1))
    assert last_error is not None
    raise last_error


def _create_once(
    *,
    idempotency_key: str,
    payer_slug: str,
    payee_slug: str,
    amount: Decimal,
    description: str,
    fp: str,
) -> tuple[Payment, bool]:
    with transaction.atomic():
        # Lock both accounts in deterministic (slug) order: two opposite
        # transfers (A->B and B->A) then queue instead of deadlocking.
        accounts = {
            account.slug: account
            for account in Account.objects.select_for_update()
            .filter(slug__in=[payer_slug, payee_slug])
            .order_by("slug")
        }
        for slug in (payer_slug, payee_slug):
            if slug not in accounts:
                raise AccountNotFound(f"Account '{slug}' does not exist.")
        payer, payee = accounts[payer_slug], accounts[payee_slug]

        # Re-check inside the lock: a concurrent duplicate that waited on
        # these rows now sees the winner's payment and replays it.
        existing = Payment.objects.filter(idempotency_key=idempotency_key).first()
        if existing is not None:
            return _replay_or_conflict(existing, fp), True

        if payer.balance < amount:
            raise InsufficientFunds(
                f"Insufficient funds: {payer_slug} has {payer.balance} BRL, "
                f"payment is {amount} BRL."
            )

        payer.balance -= amount
        payee.balance += amount
        payer.save(update_fields=["balance", "updated_at"])
        payee.save(update_fields=["balance", "updated_at"])

        payment = Payment.objects.create(
            idempotency_key=idempotency_key,
            request_fingerprint=fp,
            payer=payer,
            payee=payee,
            amount=amount,
            description=description,
        )

        # Transactional outbox: same DB transaction as the money movement.
        # Commit => payment + balances + event, all or nothing. No dual
        # write to a broker inside the request, so no "paid but no event"
        # or "event but rolled back" window.
        OutboxEvent.objects.create(
            aggregate_id=payment.id,
            event_type=EVENT_TYPE,
            payload={
                "event_type": EVENT_TYPE,
                "payment_id": str(payment.id),
                "idempotency_key": idempotency_key,
                "payer": payer_slug,
                "payee": payee_slug,
                "amount": str(amount.quantize(CENT)),
                "currency": "BRL",
                "description": description,
                "status": payment.status,
            },
        )
        return payment, False

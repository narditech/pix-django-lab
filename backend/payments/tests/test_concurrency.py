"""
Concurrent duplicates: N threads fire the SAME intention (same key, same
payload) at once -- the double-click / retry-storm / load-balancer-retry
case. Exactly one payment may commit; every caller gets that payment.

Runs against SQLite in the local suite (select_for_update is a no-op there,
so this exercises the UNIQUE-constraint + IntegrityError path and the
service's locked-database retries). On PostgreSQL the row locks serialize
the same race earlier. Either way the invariant is identical.
"""

import uuid
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest
from django.db import connection
from rest_framework.test import APIClient

from payments.models import Account, OutboxEvent, Payment

from .conftest import PAYMENTS_URL


@pytest.mark.django_db(transaction=True)
def test_concurrent_duplicates_commit_exactly_once():
    Account.objects.create(slug="alice", name="Alice", balance=Decimal("100.00"))
    Account.objects.create(slug="bob", name="Bob", balance=Decimal("0.00"))
    key = str(uuid.uuid4())
    payload = {"payer": "alice", "payee": "bob", "amount": "12.34", "description": "race"}

    def fire(_):
        try:
            client = APIClient()
            response = client.post(
                PAYMENTS_URL, payload, format="json", HTTP_IDEMPOTENCY_KEY=key
            )
            return response.status_code, response.json()
        finally:
            connection.close()  # each thread owns its DB connection

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(fire, range(8)))

    statuses = sorted(status for status, _ in results)
    assert statuses.count(201) == 1, results
    assert statuses.count(200) == 7, results
    payment_ids = {body["payment_id"] for _, body in results}
    assert len(payment_ids) == 1

    assert Payment.objects.count() == 1
    assert OutboxEvent.objects.count() == 1
    balances = {a.slug: a.balance for a in Account.objects.all()}
    assert balances == {"alice": Decimal("87.66"), "bob": Decimal("12.34")}


@pytest.mark.django_db(transaction=True)
def test_concurrent_distinct_intentions_all_commit():
    """Different keys = different intentions: no false deduplication."""
    Account.objects.create(slug="alice", name="Alice", balance=Decimal("100.00"))
    Account.objects.create(slug="bob", name="Bob", balance=Decimal("0.00"))

    def fire(_):
        try:
            client = APIClient()
            response = client.post(
                PAYMENTS_URL,
                {"payer": "alice", "payee": "bob", "amount": "10.00"},
                format="json",
                HTTP_IDEMPOTENCY_KEY=str(uuid.uuid4()),
            )
            return response.status_code
        finally:
            connection.close()

    with ThreadPoolExecutor(max_workers=5) as pool:
        statuses = list(pool.map(fire, range(5)))

    assert statuses == [201] * 5
    assert Payment.objects.count() == 5
    balances = {a.slug: a.balance for a in Account.objects.all()}
    assert balances == {"alice": Decimal("50.00"), "bob": Decimal("50.00")}

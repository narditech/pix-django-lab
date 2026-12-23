import uuid
from decimal import Decimal

import pytest
from rest_framework.test import APIClient

from payments.models import Account

PAYMENTS_URL = "/api/pix/payments/"


@pytest.fixture
def api() -> APIClient:
    return APIClient()


@pytest.fixture
def accounts(db):
    alice = Account.objects.create(slug="alice", name="Alice", balance=Decimal("100.00"))
    bob = Account.objects.create(slug="bob", name="Bob", balance=Decimal("0.00"))
    return alice, bob


@pytest.fixture
def new_key() -> str:
    return str(uuid.uuid4())


def post_payment(api, key, amount="12.34", payer="alice", payee="bob", description="test"):
    return api.post(
        PAYMENTS_URL,
        {"payer": payer, "payee": payee, "amount": amount, "description": description},
        format="json",
        HTTP_IDEMPOTENCY_KEY=key,
    )


def balances():
    return {
        a.slug: a.balance for a in Account.objects.filter(slug__in=["alice", "bob"])
    }

import uuid
from decimal import Decimal

import pytest

from payments.models import OutboxEvent, Payment

from .conftest import PAYMENTS_URL, balances, post_payment

pytestmark = pytest.mark.django_db


def test_happy_path_moves_money_once_and_writes_outbox(api, accounts, new_key):
    response = post_payment(api, new_key, amount="12.34")

    assert response.status_code == 201
    assert response.headers["Idempotent-Replayed"] == "false"
    body = response.json()
    assert body["status"] == "COMMITTED"
    assert body["amount"] == "12.34"  # string on the wire, Decimal inside
    assert body["replayed"] is False

    assert balances() == {"alice": Decimal("87.66"), "bob": Decimal("12.34")}
    payment = Payment.objects.get()
    assert isinstance(payment.amount, Decimal)
    assert str(payment.id) == body["payment_id"]

    event = OutboxEvent.objects.get()
    assert event.event_type == "pix.payment.committed"
    assert event.aggregate_id == payment.id
    assert event.published_at is None
    assert event.payload["amount"] == "12.34"
    assert event.payload["payment_id"] == body["payment_id"]


def test_idempotent_retry_replays_without_moving_money_again(api, accounts, new_key):
    first = post_payment(api, new_key)
    second = post_payment(api, new_key)
    third = post_payment(api, new_key)

    assert first.status_code == 201
    for retry in (second, third):
        assert retry.status_code == 200
        assert retry.headers["Idempotent-Replayed"] == "true"
        assert retry.json()["payment_id"] == first.json()["payment_id"]
        assert retry.json()["replayed"] is True

    assert Payment.objects.count() == 1
    assert OutboxEvent.objects.count() == 1
    assert balances() == {"alice": Decimal("87.66"), "bob": Decimal("12.34")}


def test_same_key_different_payload_is_422(api, accounts, new_key):
    assert post_payment(api, new_key, amount="12.34").status_code == 201

    conflict = post_payment(api, new_key, amount="99.99")
    assert conflict.status_code == 422
    assert conflict.json()["error"]["code"] == "idempotency_key_conflict"

    # Also a different description is a different intention for that key.
    conflict2 = post_payment(api, new_key, amount="12.34", description="other")
    assert conflict2.status_code == 422

    assert Payment.objects.count() == 1
    assert balances() == {"alice": Decimal("87.66"), "bob": Decimal("12.34")}


def test_amount_normalization_12_3_equals_12_30(api, accounts, new_key):
    assert post_payment(api, new_key, amount="12.3").status_code == 201
    replay = post_payment(api, new_key, amount="12.30")
    assert replay.status_code == 200
    assert replay.json()["replayed"] is True


def test_missing_or_invalid_idempotency_key(api, accounts):
    missing = api.post(
        PAYMENTS_URL,
        {"payer": "alice", "payee": "bob", "amount": "1.00"},
        format="json",
    )
    assert missing.status_code == 400
    assert missing.json()["error"]["code"] == "missing_idempotency_key"

    invalid = post_payment(api, "not-a-uuid")
    assert invalid.status_code == 400
    assert invalid.json()["error"]["code"] == "invalid_idempotency_key"
    assert Payment.objects.count() == 0


def test_insufficient_funds_422_and_nothing_written(api, accounts, new_key):
    response = post_payment(api, new_key, amount="100.01")
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "insufficient_funds"
    # Atomicity: no payment, no outbox event, balances untouched.
    assert Payment.objects.count() == 0
    assert OutboxEvent.objects.count() == 0
    assert balances() == {"alice": Decimal("100.00"), "bob": Decimal("0.00")}

    # The key was not spent by the failed attempt: a corrected retry works.
    ok = post_payment(api, new_key, amount="10.00")
    assert ok.status_code == 201


@pytest.mark.parametrize("amount", ["0", "0.00", "-5.00", "1.234", "abc", "", "1,00", "NaN", "Infinity", "1e30", 10**30])
def test_invalid_amounts(api, accounts, amount):
    response = post_payment(api, str(uuid.uuid4()), amount=amount)
    assert response.status_code == 400, amount
    assert Payment.objects.count() == 0
    assert OutboxEvent.objects.count() == 0


def test_float_amount_is_rejected(api, accounts, new_key):
    """JSON numbers are float -- money must arrive as a string."""
    response = api.post(
        PAYMENTS_URL,
        {"payer": "alice", "payee": "bob", "amount": 12.34},
        format="json",
        HTTP_IDEMPOTENCY_KEY=new_key,
    )
    assert response.status_code == 400
    assert Payment.objects.count() == 0


def test_self_payment_and_unknown_account(api, accounts):
    self_pay = post_payment(api, str(uuid.uuid4()), payer="alice", payee="alice")
    assert self_pay.status_code == 400

    unknown = post_payment(api, str(uuid.uuid4()), payee="carol")
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "account_not_found"
    assert Payment.objects.count() == 0


def test_exact_balance_payment_then_empty(api, accounts, new_key):
    assert post_payment(api, new_key, amount="100.00").status_code == 201
    assert balances() == {"alice": Decimal("0.00"), "bob": Decimal("100.00")}
    broke = post_payment(api, str(uuid.uuid4()), amount="0.01")
    assert broke.status_code == 422


def test_accounts_endpoint_reports_string_balances(api, accounts):
    response = api.get("/api/accounts/")
    assert response.status_code == 200
    by_slug = {a["slug"]: a for a in response.json()}
    assert by_slug["alice"]["balance"] == "100.00"
    assert by_slug["bob"]["balance"] == "0.00"

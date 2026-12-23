import uuid
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response
from rest_framework.views import exception_handler as drf_exception_handler

from .models import Account, OutboxEvent, Payment
from .outbox import drain_outbox
from .publishers import get_transport
from .serializers import (
    AccountSerializer,
    CreatePaymentSerializer,
    OutboxEventSerializer,
    PaymentSerializer,
)
from .services import PaymentError, create_payment


def _error(code: str, message: str, status_code: int) -> Response:
    return Response({"error": {"code": code, "message": message}}, status=status_code)


def exception_handler(exc, context):
    """One error shape everywhere: {"error": {"code", "message"}}."""
    if isinstance(exc, PaymentError):
        return _error(exc.code, exc.message, exc.status_code)
    response = drf_exception_handler(exc, context)
    if response is not None:
        detail = response.data
        message = str(detail.get("detail", detail)) if isinstance(detail, dict) else str(detail)
        response.data = {"error": {"code": "validation_error", "message": message, "fields": detail}}
    return response


@api_view(["GET"])
def health(request):
    return Response({"status": "ok", "service": "pix-django-lab"})


@api_view(["GET"])
def account_list(request):
    accounts = Account.objects.order_by("slug")
    return Response(AccountSerializer(accounts, many=True).data)


@api_view(["GET"])
def account_detail(request, slug: str):
    account = Account.objects.filter(slug=slug).first()
    if account is None:
        return _error("account_not_found", f"Account '{slug}' does not exist.", 404)
    return Response(AccountSerializer(account).data)


@api_view(["POST"])
def create_pix_payment(request):
    """
    POST /api/pix/payments/
    Header: Idempotency-Key: <uuid generated once per payment intention>
    Body:   {"payer": "alice", "payee": "bob", "amount": "12.34", ...}

    201 first commit · 200 replay (Idempotent-Replayed: true) ·
    422 same key/different payload or insufficient funds · 400 invalid.
    """
    key = (request.headers.get("Idempotency-Key") or "").strip()
    if not key:
        return _error(
            "missing_idempotency_key",
            "Idempotency-Key header is required: generate one UUID per "
            "payment intention and reuse it on retries.",
            status.HTTP_400_BAD_REQUEST,
        )
    try:
        uuid.UUID(key)
    except (ValueError, AttributeError):
        return _error(
            "invalid_idempotency_key",
            "Idempotency-Key must be a UUID (e.g. crypto.randomUUID()).",
            status.HTTP_400_BAD_REQUEST,
        )

    serializer = CreatePaymentSerializer(data=request.data)
    serializer.is_valid(raise_exception=True)
    payment, replayed = create_payment(
        idempotency_key=key,
        payer_slug=serializer.validated_data["payer"],
        payee_slug=serializer.validated_data["payee"],
        amount=serializer.validated_data["amount"],
        description=serializer.validated_data.get("description", ""),
    )
    body = PaymentSerializer(payment).data
    body["replayed"] = replayed
    response = Response(
        body,
        status=status.HTTP_200_OK if replayed else status.HTTP_201_CREATED,
    )
    response["Idempotent-Replayed"] = "true" if replayed else "false"
    return response


@api_view(["GET"])
def payment_list(request):
    payments = Payment.objects.select_related("payer", "payee")[:50]
    return Response(PaymentSerializer(payments, many=True).data)


@api_view(["GET"])
def outbox_list(request):
    events = OutboxEvent.objects.order_by("-created_at")[:50]
    return Response(OutboxEventSerializer(events, many=True).data)


@api_view(["POST"])
def outbox_drain(request):
    """Demo helper: drain once with the configured (fake) transport.

    In production the publisher runs as its own process
    (`manage.py publish_outbox`), never as an HTTP endpoint.
    """
    if not settings.DEMO_ENDPOINTS_ENABLED:
        return _error("demo_disabled", "Demo endpoints are disabled.", 403)
    stats = drain_outbox(get_transport())
    return Response(stats)


@api_view(["POST"])
def demo_reset(request):
    """Demo helper: alice=100.00, bob=0.00, no payments, empty outbox."""
    if not settings.DEMO_ENDPOINTS_ENABLED:
        return _error("demo_disabled", "Demo endpoints are disabled.", 403)
    with transaction.atomic():
        OutboxEvent.objects.all().delete()
        Payment.objects.all().delete()
        Account.objects.update_or_create(
            slug="alice", defaults={"name": "Alice", "balance": Decimal("100.00")}
        )
        Account.objects.update_or_create(
            slug="bob", defaults={"name": "Bob", "balance": Decimal("0.00")}
        )
    return Response({"reset": True, "accounts": AccountSerializer(Account.objects.order_by("slug"), many=True).data})
